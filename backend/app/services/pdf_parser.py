"""
PDF text extraction and chunking
Input: PDF bytes + document id. Output: chunks, each with chunk id, document id, page number and text
Raise InvalidPdf for empty, unreadable, encrypted or image-only PDFs so ingestion marks the document 'failed'
Chunks never cross a page, so every chunk can cite one page number
Chunks end at a sentence end where possible, otherwise at a space, never inside a word
"""

import re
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


def clean_text(text: str) -> str:
    # Rejoin words split across a line ("compre-\nhensive"), then collapse line breaks and runs of spaces,
    # so chunk boundaries and the snippets shown as evidence read as plain sentences
    text = re.sub(r"(\w)-\s*\n\s*([a-z])", r"\1\2", text)
    return re.sub(r"\s+", " ", text).strip()


def split_text(text: str, max_chars: int) -> list[str]:
    # Cut at the last sentence end in each window, or at the last space when the window has no
    # sentence end past its middle, so no chunk starts or ends partway through a word
    pieces: list[str] = []
    start = 0
    while start < len(text):
        end = min(start + max_chars, len(text))
        if end < len(text):
            window = text[start:end]
            sentence_end = max(window.rfind(mark) for mark in (". ", "? ", "! "))
            if sentence_end >= max_chars // 2:
                end = start + sentence_end + 1
            elif (space := window.rfind(" ")) > 0:
                end = start + space
        # Models.embed rejects blank text
        if piece := text[start:end].strip():
            pieces.append(piece)
        start = end
    return pieces


def parse_pdf(data: bytes, doc_id: str) -> list[Chunk]:
    pages = read_pages(data)
    if not pages:
        raise InvalidPdf(EMPTY)

    max_chars = get_settings().chunk_max_chars
    chunks: list[Chunk] = []
    for page_number, text in enumerate(pages, start=1):
        for piece in split_text(clean_text(text), max_chars):
            chunks.append(Chunk(f"{doc_id}_chunk_{len(chunks):03d}", doc_id, page_number, piece))

    if not chunks:
        raise InvalidPdf(NO_TEXT)
    return chunks
