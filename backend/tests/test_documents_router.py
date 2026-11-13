from dataclasses import replace
from hashlib import sha256

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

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
from app.repositories.document_db import DocumentPage, DocumentRow, DocumentStatus
from app.routers import documents
from app.schemas.auth import User

ALICE = "8f14e45f-ceea-4e7a-9f6e-1c2b3d4e5f60"
BOB = "1b2c3d4e-5f60-4a7b-8c9d-0e1f2a3b4c5d"
OWN_ID = "3c9e1a2b-4d5f-4a6b-8c7d-9e0f1a2b3c4d"
BOBS_ID = "5e1a3c4d-6f7b-4c8d-0e9f-1a2b3c4d5e6f"
PDF_BYTES = b"%PDF-1.7\n"
PDF_HASH = sha256(PDF_BYTES).hexdigest()
PDF = {"file": ("paper.pdf", PDF_BYTES, "application/pdf")}
EXPIRES = 120


def row(doc_id: str, owner_id: str, name: str) -> DocumentRow:
    return DocumentRow(
        id=doc_id,
        owner_id=owner_id,
        name=name,
        sha256="hash-" + doc_id,
        storage_path=f"{owner_id}/{doc_id}.pdf",
        status="ready",
        stage=None,
        error=None,
        created_at="2026-10-21T12:00:00+00:00",
        updated_at="2026-10-21T12:00:00+00:00",
    )


class FakeDB:
    # In-memory stand-in for DocumentDB: each user sees only their own documents; records get_all's arguments
    def __init__(self):
        self.rows = [row(OWN_ID, ALICE, "mine.pdf"), row(BOBS_ID, BOB, "bobs.pdf")]
        self.get_all_args = None
        self.steps = []
        self.create_finds_duplicate = False
        # A new hash in update hits the unique (owner_id, sha256) rule, as if another request just stored it
        self.update_finds_duplicate = False

    async def get(self, doc_id, user_id):
        return next((r for r in self.rows if r.id == doc_id and r.owner_id == user_id), None)

    async def get_all(self, user_id, **kwargs):
        self.get_all_args = kwargs
        if kwargs.get("cursor") == "bad":
            raise InvalidCursor("bad")
        visible = [r for r in self.rows if r.owner_id == user_id]
        return DocumentPage(items=visible, next_cursor="next-page")

    async def delete(self, doc_id, owner_id):
        self.steps.append(("db.delete", doc_id, owner_id))
        return True

    async def find_duplicate(self, file_hash, user_id):
        return next((r for r in self.rows if r.sha256 == file_hash and r.owner_id == user_id), None)

    async def create(self, doc_id, owner_id, name, file_hash, path):
        if self.create_finds_duplicate:
            raise DuplicateDocument(file_hash)
        self.steps.append(("db.create", doc_id, owner_id, name, file_hash, path))
        created = replace(
            row(doc_id, owner_id, name), sha256=file_hash, storage_path=path, status=DocumentStatus.PROCESSING
        )
        self.rows.append(created)
        return created

    async def update(self, doc_id, status=None, *, stage=None, error=None, name=None, sha256=None):
        if sha256 and self.update_finds_duplicate:
            raise DuplicateDocument(sha256)
        self.steps.append(("db.update", doc_id, status, name, sha256))
        existing = next(r for r in self.rows if r.id == doc_id)
        if name is not None:
            existing.name, existing.sha256 = name, sha256
        if status is not None:
            existing.status, existing.stage, existing.error = DocumentStatus(status), stage, error
        return True


class FakeStore:
    def __init__(self):
        self.signed = []
        self.steps = []
        self.replace_fails = False

    async def signed_url(self, path, expires_in):
        self.signed.append((path, expires_in))
        return f"https://signed/{path}?e={expires_in}"

    async def delete(self, path):
        self.steps.append(("store.delete", path))
        return True

    async def upload(self, path, data):
        self.steps.append(("store.upload", path))
        return path

    async def replace(self, path, data):
        if self.replace_fails:
            raise RuntimeError("storage is down")
        self.steps.append(("store.replace", path))
        return path


class Recorder:
    # Stands in for jobs, Qdrant or Neo4j: every call is added to steps as ("name.method", *args)
    def __init__(self, name, steps):
        self.name = name
        self.steps = steps

    def __getattr__(self, method):
        async def call(*args):
            self.steps.append((f"{self.name}.{method}", *args))

        return call


class FakeJobs(Recorder):
    # JobManager.start isn't async; keeps the work so a test can run it
    def start(self, doc_id, work):
        self.steps.append(("jobs.start", doc_id))
        self.work = work


# (method, path, multipart files) for every route in the router
ROUTES = [
    ("POST", "/api/documents", PDF),
    ("GET", "/api/documents", None),
    ("GET", f"/api/documents/{OWN_ID}", None),
    ("POST", f"/api/documents/{OWN_ID}/retry", None),
    ("PUT", f"/api/documents/{OWN_ID}", PDF),
    ("DELETE", f"/api/documents/{OWN_ID}", None),
    ("GET", f"/api/documents/{OWN_ID}/download", None),
]


@pytest.fixture
def db():
    return FakeDB()


@pytest.fixture
def store():
    return FakeStore()


@pytest.fixture
def steps(db, store):
    # One shared list, so a test can check the order of calls across every store
    shared = []
    db.steps = shared
    store.steps = shared
    return shared


def make_app(db=None, store=None, signed_in: bool = True, steps=None) -> FastAPI:
    steps = [] if steps is None else steps
    app = FastAPI()
    app.include_router(documents.router, prefix="/api")
    # Real auth with a JWKS URL set, so a request without a token is a 401 before any lookup
    settings = Settings(_env_file=None, supabase_jwks_url="https://example/jwks", signed_url_expires_s=EXPIRES)
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_document_db] = lambda: db or FakeDB()
    app.dependency_overrides[get_document_store] = lambda: store or FakeStore()
    app.state.jobs = FakeJobs("jobs", steps)
    app.dependency_overrides[get_jobs] = lambda: app.state.jobs
    app.dependency_overrides[get_ingestion] = lambda: Recorder("ingestion", steps)
    app.dependency_overrides[get_vector_store] = lambda: Recorder("vectors", steps)
    app.dependency_overrides[get_graph_store] = lambda: Recorder("graph", steps)
    if signed_in:
        app.dependency_overrides[current_user] = lambda: User(id=ALICE)
    return app


async def send(app: FastAPI, method: str, path: str, files=None, params=None, data=None):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.request(method, path, files=files, params=params, data=data)


def step_names(steps) -> list[str]:
    return [step[0] for step in steps]


# Auth and validation


@pytest.mark.parametrize("method,path,files", ROUTES)
async def test_every_route_requires_a_token(method, path, files):
    response = await send(make_app(signed_in=False), method, path, files)
    assert response.status_code == 401


@pytest.mark.parametrize("params", [{"limit": 500}, {"limit": 0}, {"status": "done"}])
async def test_list_rejects_bad_query_params(params):
    response = await send(make_app(), "GET", "/api/documents", params=params)
    assert response.status_code == 422


async def test_upload_requires_a_file():
    response = await send(make_app(), "POST", "/api/documents")
    assert response.status_code == 422


# list


async def test_list_returns_public_fields_and_next_cursor(db):
    response = await send(make_app(db), "GET", "/api/documents")
    assert response.status_code == 200
    body = response.json()
    assert [item["id"] for item in body["items"]] == [OWN_ID]
    assert body["next_cursor"] == "next-page"
    assert set(body["items"][0]) == {"id", "name", "status", "stage", "error", "created_at", "updated_at"}


async def test_list_passes_filters_through(db):
    params = {"status": "ready", "search": "brca", "limit": 10, "cursor": "abc"}
    await send(make_app(db), "GET", "/api/documents", params=params)
    assert db.get_all_args == {"status": "ready", "search": "brca", "limit": 10, "cursor": "abc"}


async def test_list_bad_cursor_is_400(db):
    response = await send(make_app(db), "GET", "/api/documents", params={"cursor": "bad"})
    assert response.status_code == 400


# get


async def test_get_returns_own_document(db):
    response = await send(make_app(db), "GET", f"/api/documents/{OWN_ID}")
    assert response.status_code == 200
    assert response.json()["id"] == OWN_ID


@pytest.mark.parametrize("doc_id", [BOBS_ID, "00000000-0000-4000-8000-000000000000", "not-a-uuid"])
async def test_get_hides_whether_a_document_exists(db, doc_id):
    response = await send(make_app(db), "GET", f"/api/documents/{doc_id}")
    assert response.status_code == 404
    assert response.json() == {"detail": "Document not found"}


# download


async def test_download_signs_the_stored_path(db, store):
    response = await send(make_app(db, store), "GET", f"/api/documents/{OWN_ID}/download")
    assert response.status_code == 200
    assert response.json() == {"url": f"https://signed/{ALICE}/{OWN_ID}.pdf?e={EXPIRES}", "expires_in": EXPIRES}


async def test_download_of_another_users_document_is_404(db, store):
    response = await send(make_app(db, store), "GET", f"/api/documents/{BOBS_ID}/download")
    assert response.status_code == 404
    assert store.signed == []


# upload


async def test_upload_stores_the_file_then_starts_one_job(db, store, steps):
    response = await send(make_app(db, store, steps=steps), "POST", "/api/documents", PDF)

    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "processing" and body["name"] == "paper.pdf"
    path = f"{ALICE}/{body['id']}.pdf"
    assert steps == [
        ("store.upload", path),
        ("db.create", body["id"], ALICE, "paper.pdf", PDF_HASH, path),
        ("jobs.start", body["id"]),
    ]


async def test_started_job_indexes_for_the_signed_in_user(db, store, steps):
    app = make_app(db, store, steps=steps)

    await send(app, "POST", "/api/documents", PDF)
    await app.state.jobs.work("the-job")

    assert steps[-1] == ("ingestion.run", "the-job", ALICE)


async def test_upload_over_the_size_limit_is_413(db, store, steps):
    app = make_app(db, store, steps=steps)
    app.dependency_overrides[get_settings] = lambda: Settings(_env_file=None, max_upload_mb=1)
    too_big = b"%PDF-" + b"x" * (1024 * 1024)

    response = await send(app, "POST", "/api/documents", {"file": ("big.pdf", too_big, "application/pdf")})

    assert response.status_code == 413
    assert steps == []


@pytest.mark.parametrize(
    "file",
    [
        pytest.param(("notes.txt", PDF_BYTES, "text/plain"), id="wrong content type"),
        pytest.param(("fake.pdf", b"not really a pdf", "application/pdf"), id="wrong file header"),
    ],
)
async def test_upload_of_a_non_pdf_is_415(db, store, steps, file):
    response = await send(make_app(db, store, steps=steps), "POST", "/api/documents", {"file": file})

    assert response.status_code == 415
    assert steps == []


async def test_duplicate_upload_is_409_with_the_existing_document(db, store, steps):
    db.rows[0].sha256 = PDF_HASH

    response = await send(make_app(db, store, steps=steps), "POST", "/api/documents", PDF)

    assert response.status_code == 409
    assert response.json()["detail"]["id"] == OWN_ID
    assert steps == []


async def test_another_users_identical_pdf_is_not_a_duplicate(db, store, steps):
    db.rows[1].sha256 = PDF_HASH

    response = await send(make_app(db, store, steps=steps), "POST", "/api/documents", PDF)

    assert response.status_code == 202


async def test_override_cancels_first_and_reindexes_without_touching_storage(db, store, steps):
    db.rows[0].sha256 = PDF_HASH

    response = await send(make_app(db, store, steps=steps), "POST", "/api/documents", PDF, data={"override": "true"})

    assert response.status_code == 202
    assert response.json()["id"] == OWN_ID and response.json()["status"] == "processing"
    assert steps == [
        ("jobs.cancel", OWN_ID),
        ("db.update", OWN_ID, "processing", "paper.pdf", PDF_HASH),
        ("jobs.start", OWN_ID),
    ]


async def test_upload_that_loses_a_race_removes_its_file_and_is_409(db, store, steps):
    db.create_finds_duplicate = True

    response = await send(make_app(db, store, steps=steps), "POST", "/api/documents", PDF)

    assert response.status_code == 409
    assert step_names(steps) == ["store.upload", "store.delete"]
    assert steps[0][1] == steps[1][1]


# retry


async def test_retry_of_a_failed_document_marks_it_processing_then_starts_one_job(db, store, steps):
    db.rows[0].status, db.rows[0].error = DocumentStatus.FAILED, "Indexing failed. Try again."

    response = await send(make_app(db, store, steps=steps), "POST", f"/api/documents/{OWN_ID}/retry")

    assert response.status_code == 202
    body = response.json()
    assert body["id"] == OWN_ID and body["status"] == "processing" and body["error"] is None
    assert steps == [("db.update", OWN_ID, "processing", None, None), ("jobs.start", OWN_ID)]


@pytest.mark.parametrize("current", [DocumentStatus.READY, DocumentStatus.PROCESSING])
async def test_retry_of_a_document_that_has_not_failed_is_409(db, store, steps, current):
    db.rows[0].status = current

    response = await send(make_app(db, store, steps=steps), "POST", f"/api/documents/{OWN_ID}/retry")

    assert response.status_code == 409
    assert steps == []


async def test_retry_of_another_users_document_is_404(db, store, steps):
    db.rows[1].status = DocumentStatus.FAILED

    response = await send(make_app(db, store, steps=steps), "POST", f"/api/documents/{BOBS_ID}/retry")

    assert response.status_code == 404
    assert steps == []


# replace

NEW_BYTES = b"%PDF-1.7\nnew version"
NEW_HASH = sha256(NEW_BYTES).hexdigest()
NEW_PDF = {"file": ("v2.pdf", NEW_BYTES, "application/pdf")}
OWN_PATH = f"{ALICE}/{OWN_ID}.pdf"


async def test_replace_cancels_marks_processing_swaps_the_file_then_starts_one_job(db, store, steps):
    response = await send(make_app(db, store, steps=steps), "PUT", f"/api/documents/{OWN_ID}", NEW_PDF)

    assert response.status_code == 202
    assert response.json()["name"] == "v2.pdf" and response.json()["status"] == "processing"
    assert steps == [
        ("jobs.cancel", OWN_ID),
        ("db.update", OWN_ID, "processing", "v2.pdf", NEW_HASH),
        ("store.replace", OWN_PATH),
        ("jobs.start", OWN_ID),
    ]


async def test_replace_with_the_same_file_reindexes_without_touching_storage(db, store, steps):
    db.rows[0].sha256 = PDF_HASH

    response = await send(make_app(db, store, steps=steps), "PUT", f"/api/documents/{OWN_ID}", PDF)

    assert response.status_code == 202
    assert step_names(steps) == ["jobs.cancel", "db.update", "jobs.start"]


async def test_replace_of_another_users_document_is_404_and_touches_nothing(db, store, steps):
    response = await send(make_app(db, store, steps=steps), "PUT", f"/api/documents/{BOBS_ID}", NEW_PDF)

    assert response.status_code == 404
    assert steps == []


async def test_replace_with_another_documents_pdf_is_409_and_touches_nothing(db, store, steps):
    db.rows.append(replace(row("6f2b4d5e-7a8c-4d9e-8f0a-2b3c4d5e6f70", ALICE, "other.pdf"), sha256=NEW_HASH))

    response = await send(make_app(db, store, steps=steps), "PUT", f"/api/documents/{OWN_ID}", NEW_PDF)

    assert response.status_code == 409
    assert steps == []


@pytest.mark.parametrize("before,restarted", [(DocumentStatus.READY, False), (DocumentStatus.PROCESSING, True)])
async def test_replace_that_loses_a_race_is_409_and_leaves_the_file(db, store, steps, before, restarted):
    db.rows[0].status = before
    db.update_finds_duplicate = True

    response = await send(make_app(db, store, steps=steps), "PUT", f"/api/documents/{OWN_ID}", NEW_PDF)

    assert response.status_code == 409
    # A document that was mid-indexing gets its job back, so it can't stay 'processing' forever
    assert step_names(steps) == ["jobs.cancel"] + (["jobs.start"] if restarted else [])


async def test_replace_whose_storage_fails_restores_the_old_name_and_hash_and_marks_failed(db, store, steps):
    store.replace_fails = True
    old_hash = db.rows[0].sha256

    with pytest.raises(RuntimeError):
        await send(make_app(db, store, steps=steps), "PUT", f"/api/documents/{OWN_ID}", NEW_PDF)

    assert steps == [
        ("jobs.cancel", OWN_ID),
        ("db.update", OWN_ID, "processing", "v2.pdf", NEW_HASH),
        ("db.update", OWN_ID, "failed", "mine.pdf", old_hash),
    ]
    assert db.rows[0].status == DocumentStatus.FAILED


async def test_replace_checks_the_file_like_upload(db, store, steps):
    not_pdf = {"file": ("notes.txt", b"hello", "text/plain")}

    response = await send(make_app(db, store, steps=steps), "PUT", f"/api/documents/{OWN_ID}", not_pdf)

    assert response.status_code == 415
    assert steps == []


# delete


async def test_delete_stops_the_job_then_removes_data_with_the_row_last(db, store, steps):
    app = make_app(db, store, steps=steps)

    response = await send(app, "DELETE", f"/api/documents/{OWN_ID}")

    assert response.status_code == 204
    assert steps == [
        ("jobs.cancel", OWN_ID),
        ("vectors.delete", OWN_ID),
        ("graph.delete_document", ALICE, OWN_ID),
        ("store.delete", f"{ALICE}/{OWN_ID}.pdf"),
        ("db.delete", OWN_ID, ALICE),
    ]


async def test_delete_of_another_users_document_is_404_and_touches_nothing(db, store, steps):
    app = make_app(db, store, steps=steps)

    response = await send(app, "DELETE", f"/api/documents/{BOBS_ID}")

    assert response.status_code == 404
    assert steps == []


async def test_failed_delete_keeps_the_row_so_the_user_can_try_again(db, store, steps):
    class BrokenGraph:
        async def delete_document(self, account, doc_id):
            raise RuntimeError("neo4j is down")

    app = make_app(db, store, steps=steps)
    app.dependency_overrides[get_graph_store] = BrokenGraph

    with pytest.raises(RuntimeError):
        await send(app, "DELETE", f"/api/documents/{OWN_ID}")

    assert [step[0] for step in steps] == ["jobs.cancel", "vectors.delete"]


# OpenAPI


async def test_openapi_lists_routes_and_models():
    response = await send(make_app(signed_in=False), "GET", "/openapi.json")
    spec = response.json()
    assert set(spec["paths"]) == {
        "/api/documents",
        "/api/documents/{doc_id}",
        "/api/documents/{doc_id}/retry",
        "/api/documents/{doc_id}/download",
    }
    schemas = spec["components"]["schemas"]
    assert {"DocumentRecord", "DocumentList", "SignedUrl"} <= set(schemas)
    # Internal columns must never be part of the public shape
    assert not {"owner_id", "sha256", "storage_path"} & set(schemas["DocumentRecord"]["properties"])
