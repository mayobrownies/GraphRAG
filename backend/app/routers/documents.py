"""
Authentication should be validated before any of these calls work
upload a PDF to the user's library: check type and size, detect duplicates with an override option (3.4.6),
start ingestion in the background, return DocumentRecord
list the user's library, with status
retry a failed document
replace a document's PDF, which re-indexes it
delete a document from the library, which also removes it from every group (groups router adds and removes members)
signed URL to open the source PDF

Upload, retry and replace all end by handing the doc_id to ingestion; this router never writes to Qdrant or Neo4j
Delete is the only route that cleans the vector and graph stores
override: when the user already owns this PDF, re-index that same document instead of returning 409
Download returns a short-lived signed URL, so the browser fetches the PDF from Supabase Storage, not through the API
Retry only restarts a 'failed' document; replace swaps the PDF under the same doc_id and storage path, then re-indexes it
Auth runs before anything else, so a missing token is always 401
"""

from hashlib import sha256
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status

from app.core.auth import current_user
from app.core.config import Settings, get_settings
from app.core.deps import (
    get_document_db,
    get_document_store,
    get_graph_store,
    get_ingestion,
    get_jobs,
    get_vector_store,
)
from app.core.errors import DuplicateDocument, InvalidCursor
from app.repositories.document_db import MAX_PAGE_SIZE, DocumentDB, DocumentRow, DocumentStatus
from app.repositories.document_store import DocumentStore
from app.repositories.graph_store import GraphStore
from app.repositories.vector_store import VectorStore
from app.schemas.auth import User
from app.schemas.documents import DocumentList, DocumentRecord, SignedUrl
from app.services.ingestion import Ingestion
from app.services.jobs import JobManager

router = APIRouter(prefix="/documents", tags=["documents"])

NOT_FOUND = {status.HTTP_404_NOT_FOUND: {"description": "Missing, or not visible to this user"}}
BAD_FILE = {
    status.HTTP_413_CONTENT_TOO_LARGE: {"description": "Larger than MAX_UPLOAD_MB"},
    status.HTTP_415_UNSUPPORTED_MEDIA_TYPE: {"description": "Not a PDF"},
}


async def find_own(db: DocumentDB, doc_id: str, user: User) -> DocumentRow:
    # One 404 for unknown, invalid and other users' ids, so nothing reveals that a document exists
    row = await db.get(doc_id, user.id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
    return row


async def read_pdf(file: UploadFile, settings: Settings) -> bytes:
    # One byte past the limit is enough to know it's too big, without loading a huge file into memory
    data = await file.read(settings.max_upload_bytes + 1)
    if len(data) > settings.max_upload_bytes:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, f"PDFs can be at most {settings.max_upload_mb} MB")
    # The content type comes from the browser, so also check the file really starts like a PDF
    if file.content_type != "application/pdf" or not data.startswith(b"%PDF-"):
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "Only PDF files can be uploaded")
    return data


def pdf_name(file: UploadFile) -> str:
    # Paper names can't be blank, and the browser's filename isn't guaranteed
    return (file.filename or "").strip() or "document.pdf"


def start_ingestion(jobs: JobManager, ingestion: Ingestion, doc_id: str, user: User) -> None:
    jobs.start(doc_id, lambda job: ingestion.run(job, user.id))


@router.post(
    "",
    status_code=status.HTTP_202_ACCEPTED,
    responses={status.HTTP_409_CONFLICT: {"description": "Duplicate PDF; detail holds the existing document"}, **BAD_FILE},
)
async def upload_document(
    file: UploadFile = File(...),
    override: bool = Form(False),
    user: User = Depends(current_user),
    db: DocumentDB = Depends(get_document_db),
    store: DocumentStore = Depends(get_document_store),
    jobs: JobManager = Depends(get_jobs),
    ingestion: Ingestion = Depends(get_ingestion),
    settings: Settings = Depends(get_settings),
) -> DocumentRecord:
    data = await read_pdf(file, settings)
    file_hash = sha256(data).hexdigest()
    name = pdf_name(file)

    duplicate = await db.find_duplicate(file_hash, user.id)
    if duplicate and not override:
        existing = DocumentRecord.model_validate(duplicate).model_dump(mode="json")
        raise HTTPException(status.HTTP_409_CONFLICT, detail=existing)
    if duplicate:
        # Same hash means the stored PDF is already identical, so only the index is rebuilt
        # Cancel first, or the old job could finish and mark the document 'ready' during the update
        await jobs.cancel(duplicate.id)
        await db.update(duplicate.id, "processing", name=name, sha256=file_hash)
        start_ingestion(jobs, ingestion, duplicate.id, user)
        return DocumentRecord.model_validate(await find_own(db, duplicate.id, user))

    doc_id = str(uuid4())
    path = DocumentStore.path_for(doc_id, user.id)
    await store.upload(path, data)
    try:
        row = await db.create(doc_id, user.id, name, file_hash, path)
    except DuplicateDocument as error:
        # Two uploads of the same PDF raced past the check above, and the database's unique rule rejected this one
        await store.delete(path)
        raise HTTPException(status.HTTP_409_CONFLICT, "This PDF is already in your library") from error

    # The UI polls the document list for progress
    start_ingestion(jobs, ingestion, doc_id, user)
    return DocumentRecord.model_validate(row)


@router.get("", responses={status.HTTP_400_BAD_REQUEST: {"description": "Invalid cursor"}})
async def list_documents(
    status_filter: DocumentStatus | None = Query(None, alias="status"),
    search: str | None = None,
    limit: int = Query(50, ge=1, le=MAX_PAGE_SIZE),
    # next_cursor from the previous page; omit for the first page
    cursor: str | None = None,
    user: User = Depends(current_user),
    db: DocumentDB = Depends(get_document_db),
) -> DocumentList:
    # get_all returns only the user's own documents
    try:
        page = await db.get_all(user.id, status=status_filter, search=search, limit=limit, cursor=cursor)
    except InvalidCursor as error:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid cursor") from error
    return DocumentList(items=[DocumentRecord.model_validate(row) for row in page.items], next_cursor=page.next_cursor)


@router.get("/{doc_id}", responses=NOT_FOUND)
async def get_document(
    doc_id: str,
    user: User = Depends(current_user),
    db: DocumentDB = Depends(get_document_db),
) -> DocumentRecord:
    return DocumentRecord.model_validate(await find_own(db, doc_id, user))


@router.post(
    "/{doc_id}/retry",
    status_code=status.HTTP_202_ACCEPTED,
    responses={**NOT_FOUND, status.HTTP_409_CONFLICT: {"description": "Document is not 'failed'"}},
)
async def retry_document(
    doc_id: str,
    user: User = Depends(current_user),
    db: DocumentDB = Depends(get_document_db),
    jobs: JobManager = Depends(get_jobs),
    ingestion: Ingestion = Depends(get_ingestion),
) -> DocumentRecord:
    row = await find_own(db, doc_id, user)
    # A processing document already has a job, and a ready one has nothing to retry
    if row.status != DocumentStatus.FAILED:
        raise HTTPException(status.HTTP_409_CONFLICT, "Only failed documents can be retried")
    # A new status clears the old stage and error, so the UI stops showing the last failure
    await db.update(row.id, "processing")
    # Same doc_id and stored PDF; ingestion clears any partial vectors and graph data from the failed run
    start_ingestion(jobs, ingestion, row.id, user)
    return DocumentRecord.model_validate(await find_own(db, row.id, user))


@router.put(
    "/{doc_id}",
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        **NOT_FOUND,
        status.HTTP_409_CONFLICT: {"description": "Same PDF as another of the user's documents"},
        **BAD_FILE,
    },
)
async def replace_document(
    doc_id: str,
    file: UploadFile = File(...),
    user: User = Depends(current_user),
    db: DocumentDB = Depends(get_document_db),
    store: DocumentStore = Depends(get_document_store),
    jobs: JobManager = Depends(get_jobs),
    ingestion: Ingestion = Depends(get_ingestion),
    settings: Settings = Depends(get_settings),
) -> DocumentRecord:
    # Every check that can reject the request runs before anything changes
    data = await read_pdf(file, settings)
    row = await find_own(db, doc_id, user)
    file_hash = sha256(data).hexdigest()
    duplicate = await db.find_duplicate(file_hash, user.id)
    if duplicate and duplicate.id != row.id:
        raise HTTPException(status.HTTP_409_CONFLICT, "This PDF is already in your library")
    # Kept before the update below, to decide on the file swap and to restore the row if it fails
    old_name, old_hash, old_status = row.name, row.sha256, row.status

    # Cancel first, or the old job could finish and mark the document 'ready' during the replace
    await jobs.cancel(row.id)
    try:
        # 'processing' before the file changes keeps the document out of retrieval meanwhile
        await db.update(row.id, "processing", name=pdf_name(file), sha256=file_hash)
    except DuplicateDocument as error:
        # Another request stored the same PDF after the check above; the row is unchanged
        # Restart the job cancelled above, so a document that was mid-indexing doesn't stay 'processing' forever
        if old_status == DocumentStatus.PROCESSING:
            start_ingestion(jobs, ingestion, row.id, user)
        raise HTTPException(status.HTTP_409_CONFLICT, "This PDF is already in your library") from error

    # Same hash means the stored file is already identical, so only the index is rebuilt
    if file_hash != old_hash:
        try:
            await store.replace(row.storage_path, data)
        except Exception:
            # Storage still holds the old file, so put back its name and hash and let the user retry
            await db.update(
                row.id, "failed", error="Replacing the file failed. Try again.", name=old_name, sha256=old_hash
            )
            raise

    # Same doc_id and path; ingestion clears the old vectors and starts a new graph revision
    start_ingestion(jobs, ingestion, row.id, user)
    return DocumentRecord.model_validate(await find_own(db, row.id, user))


@router.delete("/{doc_id}", status_code=status.HTTP_204_NO_CONTENT, responses=NOT_FOUND)
async def delete_document(
    doc_id: str,
    user: User = Depends(current_user),
    db: DocumentDB = Depends(get_document_db),
    store: DocumentStore = Depends(get_document_store),
    vectors: VectorStore = Depends(get_vector_store),
    graph: GraphStore = Depends(get_graph_store),
    jobs: JobManager = Depends(get_jobs),
) -> None:
    row = await find_own(db, doc_id, user)
    # Waits until any running job has stopped, so it can't write after the cleanup below
    await jobs.cancel(row.id)
    # find_own checked ownership, so deleting vectors by doc id alone is safe
    await vectors.delete(row.id)
    await graph.delete_document(user.id, row.id)
    await store.delete(row.storage_path)
    # The row goes last, which also removes it from every group
    # If an earlier step fails, the document still exists and the user can delete it again
    await db.delete(row.id, user.id)


@router.get("/{doc_id}/download", responses=NOT_FOUND)
async def download_document(
    doc_id: str,
    user: User = Depends(current_user),
    db: DocumentDB = Depends(get_document_db),
    store: DocumentStore = Depends(get_document_store),
    settings: Settings = Depends(get_settings),
) -> SignedUrl:
    row = await find_own(db, doc_id, user)
    url = await store.signed_url(row.storage_path, settings.signed_url_expires_s)
    return SignedUrl(url=url, expires_in=settings.signed_url_expires_s)
