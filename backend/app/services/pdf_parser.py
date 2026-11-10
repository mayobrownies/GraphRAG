"""
PDF text extraction and chunking
Input: PDF bytes + document id. Output: chunks, each with chunk id, document id, page number and text
Raise InvalidPdf for empty, unreadable, encrypted or image-only PDFs so ingestion marks the document 'failed'
Chunks never cross a page, so every chunk can cite one page number
"""

from dataclasses import dataclass
from io import BytesIO

from pypdf import PdfReader
from pypdf.errors import EmptyFileError

from app.core.config import get_settings
from app.core.errors import InvalidPdf

EMPTY = "This PDF is empty."
UNREADABLE = "This PDF can't be read. The file may be damaged."
ENCRYPTED = "This PDF is password protected. Remove the password and try again."
NO_TEXT = "No text was found in this PDF. Scanned or image-only PDFs aren't supported."


@dataclass(frozen=True)
class Chunk:
    chunk_id: str
    doc_id: str
    page: int
    text: str


def read_pages(data: bytes) -> list[str]:
    # Malformed PDFs make pypdf raise many error types, so anything it raises here means an unreadable file
    try:
        reader = PdfReader(BytesIO(data))
    except EmptyFileError as error:
        raise InvalidPdf(EMPTY) from error
    except Exception as error:
        raise InvalidPdf(UNREADABLE) from error

    if reader.is_encrypted:
        raise InvalidPdf(ENCRYPTED)

    try:
        # extract_text can return an empty string for a page that holds only images
        return [page.extract_text() or "" for page in reader.pages]
    except Exception as error:
        raise InvalidPdf(UNREADABLE) from error


def parse_pdf(data: bytes, doc_id: str) -> list[Chunk]:
    pages = read_pages(data)
    if not pages:
        raise InvalidPdf(EMPTY)

    max_chars = get_settings().chunk_max_chars
    chunks: list[Chunk] = []
    for page_number, text in enumerate(pages, start=1):
        for start in range(0, len(text), max_chars):
            piece = text[start : start + max_chars]
            # Models.embed rejects blank text, and a fixed cut can land on a run of only spaces
            if piece.strip():
                chunks.append(Chunk(f"{doc_id}_chunk_{len(chunks):03d}", doc_id, page_number, piece))

    if not chunks:
        raise InvalidPdf(NO_TEXT)
    return chunks
