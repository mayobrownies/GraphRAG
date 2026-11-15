"""
PDF text extraction and chunking
Input: PDF bytes + document id. Output: chunks, each with chunk id, document id, page number and text
Raise InvalidPdf for empty, unreadable, encrypted or image-only PDFs so ingestion marks the document 'failed'
Chunks hold whole sentences and run across page breaks, so evidence never starts or stops mid-sentence;
a chunk cites the page where its text starts
Each chunk repeats the end of the one before (up to OVERLAP_CHARS of whole sentences), so a point made
across a chunk boundary is still readable in either chunk
Only a single sentence longer than the chunk size is split, at spaces, never inside a word
"""

import re
from bisect import bisect_right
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

# Most characters of whole sentences a chunk repeats from the end of the chunk before it
OVERLAP_CHARS = 300
# A period after these words (lowercased, without the period) doesn't end a sentence: "et al. (2017)", "Fig. 2"
ABBREVIATIONS = frozenset({
    "al", "e.g", "i.e", "cf", "vs", "etc", "fig", "figs", "eq", "eqs", "sec", "tab", "no", "vol", "pp",
    "ch", "ref", "refs", "approx", "dr", "prof", "mr", "ms", "st", "u.s",
})
# Sentence end: . ? or ! (plus closing quotes or brackets), whitespace, then what can start a sentence
SENTENCE_END = re.compile(r"[.?!][\"')\]]*\s+(?=[\"'(\[]?[A-Z0-9])")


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


def join_pages(pages: list[str]) -> tuple[str, list[int]]:
    # One text for the whole document, plus where each page starts in it. A word hyphenated across
    # a page break ("compre-" / "hensive") is rejoined, as clean_text does within a page
    text = ""
    starts = []
    for page in pages:
        page = clean_text(page)
        if text and page and re.search(r"\w-$", text) and page[0].islower():
            text = text[:-1]
        elif text and page:
            text += " "
        starts.append(len(text))
        text += page
    return text, starts


def split_sentences(text: str) -> list[tuple[int, str]]:
    # (start offset, sentence) pairs. A period after an abbreviation or an initial ("A. Vaswani") is skipped
    sentences = []
    start = 0
    for match in SENTENCE_END.finditer(text):
        word = text[start:match.start()].rsplit(" ", 1)[-1].lstrip("\"'([").lower()
        if word in ABBREVIATIONS or (len(word) == 1 and word.isalpha()):
            continue
        # Keep the mark and any closing quote or bracket; drop the whitespace after them
        sentences.append((start, text[start:match.start() + len(match.group().rstrip())]))
        start = match.end()
    if tail := text[start:].strip():
        sentences.append((start, tail))
    return sentences


def split_long(sentence: str, max_chars: int) -> list[str]:
    # A sentence longer than a chunk (a table or figure read as text) is cut at spaces
    pieces = []
    while len(sentence) > max_chars:
        cut = sentence.rfind(" ", 0, max_chars + 1)
        cut = cut if cut > 0 else max_chars
        pieces.append(sentence[:cut].rstrip())
        sentence = sentence[cut:].lstrip()
    return [*pieces, sentence] if sentence else pieces


def pack(sentences: list[tuple[int, str]], max_chars: int, overlap: int = OVERLAP_CHARS) -> list[tuple[int, str]]:
    # Fill each chunk with whole sentences up to max_chars; (start offset, text) per chunk.
    # A new chunk first repeats the last sentences of the one before, up to `overlap` characters
    units = [(start, piece) for start, sentence in sentences for piece in split_long(sentence, max_chars)]
    chunks = []
    current: list[tuple[int, str]] = []
    size = 0
    for unit in units:
        if current and size + 1 + len(unit[1]) > max_chars:
            chunks.append(current)
            carried: list[tuple[int, str]] = []
            carried_size = -1
            for previous in reversed(current):
                if carried_size + 1 + len(previous[1]) > overlap:
                    break
                carried.insert(0, previous)
                carried_size += 1 + len(previous[1])
            # Drop repeated sentences that would leave no room for the new one
            while carried and carried_size + 1 + len(unit[1]) > max_chars:
                carried_size -= 1 + len(carried.pop(0)[1])
            current, size = carried, max(carried_size, 0)
        size += (1 if current else 0) + len(unit[1])
        current.append(unit)
    if current:
        chunks.append(current)
    return [(chunk[0][0], " ".join(text for _, text in chunk)) for chunk in chunks]


def parse_pdf(data: bytes, doc_id: str) -> list[Chunk]:
    pages = read_pages(data)
    if not pages:
        raise InvalidPdf(EMPTY)

    text, page_starts = join_pages(pages)
    chunks: list[Chunk] = []
    for start, piece in pack(split_sentences(text), get_settings().chunk_max_chars):
        # The page holding the chunk's first character: the last page that starts at or before it
        page_number = bisect_right(page_starts, start)
        chunks.append(Chunk(f"{doc_id}_chunk_{len(chunks):03d}", doc_id, page_number, piece))

    if not chunks:
        raise InvalidPdf(NO_TEXT)
    return chunks
