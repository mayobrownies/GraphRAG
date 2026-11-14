import pytest

from app.core.errors import InvalidPdf
from app.services import pdf_parser
from app.services.pdf_parser import parse_pdf


class FakePage:
    def __init__(self, text: str = "", error: Exception | None = None):
        self.text = text
        self.error = error

    def extract_text(self) -> str:
        if self.error:
            raise self.error
        return self.text


@pytest.fixture
def use_pages(monkeypatch):
    """Replace pypdf's reader, so tests control exactly what the parser receives."""
    def install(*pages: FakePage, encrypted: bool = False):
        reader = type("FakeReader", (), {"is_encrypted": encrypted, "pages": list(pages)})
        monkeypatch.setattr(pdf_parser, "PdfReader", lambda stream: reader)

    return install


def failure_message(data: bytes = b"unused") -> str:
    with pytest.raises(InvalidPdf) as error:
        parse_pdf(data, "doc-1")
    return str(error.value)


# Cutting text into chunks


def test_cuts_a_long_page_every_2000_characters(use_pages):
    use_pages(FakePage("a" * 2000 + "b" * 2000 + "c"))

    chunks = parse_pdf(b"unused", "doc-1")

    assert [chunk.text for chunk in chunks] == ["a" * 2000, "b" * 2000, "c"]
    assert all(chunk.page == 1 and chunk.doc_id == "doc-1" for chunk in chunks)


def test_chunk_ids_count_up_across_pages(use_pages):
    use_pages(FakePage("one"), FakePage("two"))

    chunks = parse_pdf(b"unused", "doc-1")

    assert [chunk.chunk_id for chunk in chunks] == ["doc-1_chunk_000", "doc-1_chunk_001"]


def test_page_numbers_stay_correct_after_a_page_with_no_text(use_pages):
    use_pages(FakePage(""), FakePage("second page"))

    assert [chunk.page for chunk in parse_pdf(b"unused", "doc-1")] == [2]


def test_blank_chunks_are_skipped_and_leave_no_gap_in_ids(use_pages):
    use_pages(FakePage("a" * 2000 + " " * 2000 + "b"))

    chunks = parse_pdf(b"unused", "doc-1")

    assert [chunk.text for chunk in chunks] == ["a" * 2000, "b"]
    assert [chunk.chunk_id for chunk in chunks] == ["doc-1_chunk_000", "doc-1_chunk_001"]


# PDFs that can't be indexed


def test_no_pages(use_pages):
    use_pages()
    assert failure_message() == pdf_parser.EMPTY


def test_password_protected(use_pages):
    use_pages(FakePage("secret"), encrypted=True)
    assert failure_message() == pdf_parser.ENCRYPTED


def test_no_text_on_any_page(use_pages):
    use_pages(FakePage(""), FakePage(""))
    assert failure_message() == pdf_parser.NO_TEXT


def test_page_that_crashes_extraction(use_pages):
    use_pages(FakePage(error=KeyError("/Font")))
    assert failure_message() == pdf_parser.UNREADABLE


# These two use the real pypdf, to confirm how it fails on bad input


def test_empty_file():
    assert failure_message(b"") == pdf_parser.EMPTY


def test_not_a_pdf():
    assert failure_message(b"this is not a pdf") == pdf_parser.UNREADABLE
