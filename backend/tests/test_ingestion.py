from types import SimpleNamespace

import pytest

from app.core.errors import InvalidPdf, JobCancelled
from app.repositories.graph_store import StaleGraphWrite
from app.services import ingestion as ingestion_module
from app.services.ingestion import GENERIC_FAILURE, Ingestion
from app.services.jobs import Job
from app.services.pdf_parser import Chunk

DOC = "doc-1"
OWNER = "user-1"
CHUNKS = [Chunk("c0", DOC, 1, "first"), Chunk("c1", DOC, 2, "second")]
VECTORS = {"first": [1.0, 0.0], "second": [0.0, 1.0]}
SUCCESSFUL_RUN = [
    "stage", "download",
    "stage", "embed",
    "stage", "delete", "insert",
    "stage", "begin_document", "add_paper",
    "status:ready",
]


class FakeBackends:
    """Stands in for the database, storage, Qdrant, Neo4j and the models, and records every call in order."""

    def __init__(self, job: Job):
        self.job = job
        self.row = SimpleNamespace(name="paper.pdf", storage_path="user-1/doc-1.pdf")
        self.calls: list[str] = []
        self.failures: dict[str, Exception] = {}
        self.cancel_after: str | None = None
        self.stages: list[str] = []
        self.error: str | None = None
        self.embed_batches: list[list[str]] = []
        self.inserted = []
        self.paper = None
        self.graph_args = None

    def record(self, name: str) -> None:
        self.calls.append(name)
        if name == self.cancel_after:
            self.job.cancel()
        if name in self.failures:
            raise self.failures[name]

    async def get(self, doc_id, owner_id):
        return self.row

    async def update(self, doc_id, status=None, *, stage=None, error=None):
        if status:
            self.error = error
            self.record(f"status:{status}")
        else:
            self.stages.append(stage)
            self.record("stage")

    async def download(self, path):
        self.record("download")
        return b"pdf bytes"

    async def embed(self, texts):
        self.embed_batches.append(texts)
        self.record("embed")
        return [VECTORS[text] for text in texts]

    async def delete(self, doc_id):
        self.record("delete")

    async def insert(self, chunks):
        self.inserted = chunks
        self.record("insert")

    async def begin_document(self, account, doc_id):
        self.record("begin_document")
        return 7

    async def add_paper(self, account, revision, paper):
        self.graph_args = (account, revision)
        self.paper = paper
        self.record("add_paper")
        return [{"doc_id": "doc-2", "weight": 0.8}]

    async def delete_document(self, account, doc_id):
        self.record("delete_document")


@pytest.fixture(autouse=True)
def parser(monkeypatch):
    monkeypatch.setattr(ingestion_module, "parse_pdf", lambda data, doc_id: CHUNKS)


@pytest.fixture
def job():
    return Job(DOC)


@pytest.fixture
def backends(job):
    return FakeBackends(job)


async def run(backends, job, batch_size=16):
    await Ingestion(backends, backends, backends, backends, backends, batch_size).run(job, OWNER)


# A successful run


async def test_runs_every_step_in_order_with_ready_last(backends, job):
    await run(backends, job)

    assert backends.calls == SUCCESSFUL_RUN


async def test_saves_each_chunk_with_its_owner_page_and_vector(backends, job):
    await run(backends, job)

    saved = [(c.chunk_id, c.account, c.page, c.text, c.vector) for c in backends.inserted]
    assert saved == [
        ("c0", OWNER, 1, "first", [1.0, 0.0]),
        ("c1", OWNER, 2, "second", [0.0, 1.0]),
    ]


async def test_paper_vector_is_the_average_of_its_chunks(backends, job):
    await run(backends, job)

    assert backends.paper.embedding == (0.5, 0.5)
    assert backends.paper.doc_id == DOC and backends.paper.name == "paper.pdf"
    assert backends.graph_args == (OWNER, 7)


async def test_embeds_chunks_in_batches(backends, job):
    await run(backends, job, batch_size=1)

    assert backends.embed_batches == [["first"], ["second"]]


async def test_stops_quietly_if_the_document_is_gone(backends, job):
    backends.row = None

    await run(backends, job)

    assert backends.calls == []


# Cancelled jobs


@pytest.mark.parametrize("step", ["download", "embed", "delete", "insert", "begin_document", "add_paper"])
async def test_cancelling_during_a_step_stops_all_later_writes(backends, job, step):
    backends.cancel_after = step

    with pytest.raises(JobCancelled):
        await run(backends, job)

    assert backends.calls[-1] == step


async def test_stale_graph_write_counts_as_cancelled(backends, job):
    backends.failures["add_paper"] = StaleGraphWrite("replaced")

    with pytest.raises(JobCancelled):
        await run(backends, job)

    assert backends.calls[-1] == "add_paper"


async def test_error_after_cancel_counts_as_cancelled(backends, job):
    backends.cancel_after = "embed"
    backends.failures["embed"] = RuntimeError("ollama stopped")

    with pytest.raises(JobCancelled):
        await run(backends, job)

    assert backends.calls[-1] == "embed"


# Failures


async def test_failure_removes_partial_data_and_marks_failed(backends, job):
    backends.failures["add_paper"] = RuntimeError("neo4j is down")

    await run(backends, job)

    assert backends.calls[-3:] == ["delete", "delete_document", "status:failed"]
    assert backends.error == GENERIC_FAILURE


async def test_invalid_pdf_shows_its_message_to_the_user(backends, job, monkeypatch):
    def reject(data, doc_id):
        raise InvalidPdf("This PDF is password protected.")

    monkeypatch.setattr(ingestion_module, "parse_pdf", reject)

    await run(backends, job)

    assert backends.error == "This PDF is password protected."
    assert backends.calls[-1] == "status:failed"


async def test_failed_cleanup_still_marks_the_document_failed(backends, job):
    backends.failures["add_paper"] = RuntimeError("neo4j is down")
    backends.failures["delete_document"] = RuntimeError("still down")

    await run(backends, job)

    assert backends.calls[-1] == "status:failed"
