"""
Document ingestion pipeline
download PDF -> pdf_parser -> embed chunks (models.embed) -> vector_store write
-> extract entities and relations from each chunk (extraction.extract, LangChain's LLMGraphTransformer)
-> graph_store.begin_document, add_chunk for each chunk with entities, then add_paper with the paper's embedding
(graph_schema.Paper) -> mark 'ready'
The paper's embedding is the average of its chunk vectors
Update the status/progress message in document_db at each step
'ready' is written last: retrieval only uses 'ready' documents, so half-finished work is never visible
On error: mark 'failed' with a short message for the user, log the details, and remove any partial index records
One job per document at a time - if a document is deleted or replaced, its old job must not write to Neo4j or Qdrant (see jobs.py)
A cancelled job changes nothing else, because whoever cancelled it now owns the document
A retry reuses the same document id
"""

import asyncio
import logging
import time
from dataclasses import dataclass

from app.core.errors import InvalidPdf, JobCancelled
from app.graph_schema import GraphChunk, Paper
from app.models import Models
from app.repositories.document_db import DocumentDB
from app.repositories.document_store import DocumentStore
from app.repositories.graph_store import GraphStore, StaleGraphWrite
from app.repositories.vector_store import ChunkVector, VectorStore
from app.services.extraction import extract, graph_transformer, is_bibliography
from app.services.jobs import Job
from app.services.pdf_parser import Chunk, parse_pdf

logger = logging.getLogger(__name__)

GENERIC_FAILURE = "Indexing failed. Try again."


def average(vectors: list[list[float]]) -> list[float]:
    return [sum(column) / len(vectors) for column in zip(*vectors)]


@dataclass
class Ingestion:
    db: DocumentDB
    store: DocumentStore
    vectors: VectorStore
    graph: GraphStore
    models: Models
    embed_batch_size: int = 16

    async def run(self, job: Job, owner_id: str) -> None:
        started = time.monotonic()
        logger.info("Document %s: indexing started", job.doc_id)
        try:
            await self._index(job, owner_id)
        except JobCancelled:
            logger.info("Document %s: stopped after %.1fs, job cancelled", job.doc_id, time.monotonic() - started)
            raise
        except StaleGraphWrite as error:
            # A newer job or a delete took over this document after this job started
            logger.info("Document %s: stopped, a newer revision owns the graph entry", job.doc_id)
            raise JobCancelled(job.doc_id) from error
        except Exception as error:
            if job.cancelled:
                logger.info("Document %s: error after cancel, ignoring it: %r", job.doc_id, error)
                raise JobCancelled(job.doc_id) from error
            if isinstance(error, InvalidPdf):
                # The user's file is the problem, so there's no bug to trace
                logger.warning("Document %s: rejected: %s", job.doc_id, error)
            else:
                logger.exception("Document %s: indexing failed after %.1fs", job.doc_id, time.monotonic() - started)
            await self._remove_partial_data(job.doc_id, owner_id)
            message = str(error) if isinstance(error, InvalidPdf) else GENERIC_FAILURE
            await self.db.update(job.doc_id, "failed", error=message)
            logger.info("Document %s: marked failed", job.doc_id)
        else:
            logger.info("Document %s: indexing finished in %.1fs", job.doc_id, time.monotonic() - started)

    async def _index(self, job: Job, owner_id: str) -> None:
        doc_id = job.doc_id
        row = await self.db.get(doc_id, owner_id)
        if row is None:
            logger.warning("Document %s: no longer exists, nothing to index", doc_id)
            return

        await self._set_stage(job, "Reading PDF")
        data = await self.store.download(row.storage_path)
        # Parsing is slow CPU work, so run it off the event loop to keep the server responding
        chunks = await asyncio.to_thread(parse_pdf, data, doc_id)
        logger.info(
            "Document %s: parsed %d bytes into %d chunks across %d pages",
            doc_id, len(data), len(chunks), len({chunk.page for chunk in chunks}),
        )

        embeddings = await self._embed(job, chunks)

        await self._set_stage(job, "Saving chunks")
        # Re-inserting a chunk overwrites its point, but a replaced PDF may have fewer chunks, so clear the old ones first
        job.check()
        await self.vectors.delete(doc_id)
        job.check()
        await self.vectors.insert(
            [
                ChunkVector(chunk.doc_id, chunk.chunk_id, owner_id, chunk.page, chunk.text, embedding)
                for chunk, embedding in zip(chunks, embeddings, strict=True)
            ]
        )
        logger.info("Document %s: saved %d chunks to Qdrant", doc_id, len(chunks))

        extracted = await self._extract(job, chunks)

        await self._set_stage(job, "Linking paper")
        job.check()
        revision = await self.graph.begin_document(owner_id, doc_id)
        for graph_chunk in extracted:
            job.check()
            await self.graph.add_chunk(owner_id, revision, graph_chunk)
        logger.info(
            "Document %s: saved %d entity mentions and %d relations", doc_id,
            sum(len(c.entities) for c in extracted), sum(len(c.relations) for c in extracted),
        )
        job.check()
        links = await self.graph.add_paper(owner_id, revision, Paper(doc_id, row.name, average(embeddings)))
        logger.info("Document %s: added to graph at revision %d with %d links", doc_id, revision, len(links))

        job.check()
        await self.db.update(doc_id, "ready")
        logger.info("Document %s: marked ready", doc_id)

    async def _embed(self, job: Job, chunks: list[Chunk]) -> list[list[float]]:
        # Small batches let a cancel take effect quickly and show progress on long papers
        started = time.monotonic()
        embeddings: list[list[float]] = []
        for start in range(0, len(chunks), self.embed_batch_size):
            await self._set_stage(job, f"Embedding chunks ({start} of {len(chunks)})")
            batch = chunks[start : start + self.embed_batch_size]
            embeddings.extend(await self.models.embed([chunk.text for chunk in batch]))
            logger.debug("Document %s: embedded %d of %d chunks", job.doc_id, len(embeddings), len(chunks))
        logger.info("Document %s: embedded %d chunks in %.1fs", job.doc_id, len(chunks), time.monotonic() - started)
        return embeddings

    async def _extract(self, job: Job, chunks: list[Chunk]) -> list[GraphChunk]:
        # Every reply is collected before the graph is touched, so a failure here leaves nothing to clean up
        # and the old revision stays readable until the new one is written
        started = time.monotonic()
        transformer = graph_transformer(self.models.llm)
        extracted: list[GraphChunk] = []
        skipped = []
        for number, chunk in enumerate(chunks, 1):
            await self._set_stage(job, f"Extracting entities ({number} of {len(chunks)})")
            if is_bibliography(chunk.text):
                skipped.append(chunk.chunk_id)
                continue
            result = await extract(transformer, chunk)
            if result.entities:
                extracted.append(result)
        logger.info(
            "Document %s: extracted entities from %d of %d chunks in %.1fs; skipped reference chunks %s",
            job.doc_id, len(extracted), len(chunks), time.monotonic() - started, skipped,
        )
        return extracted

    async def _set_stage(self, job: Job, stage: str) -> None:
        job.check()
        await self.db.update(job.doc_id, stage=stage)

    async def _remove_partial_data(self, doc_id: str, owner_id: str) -> None:
        # One store being down must not stop the other cleanup or the 'failed' status
        for name, remove in (
            ("vectors", self.vectors.delete(doc_id)),
            ("graph", self.graph.delete_document(owner_id, doc_id)),
        ):
            try:
                await remove
                logger.info("Document %s: removed partial %s data", doc_id, name)
            except Exception:
                logger.exception("Could not remove partial %s data for document %s", name, doc_id)
