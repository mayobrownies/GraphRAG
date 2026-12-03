"""Retrieve evidence from one owned group and pass it to answer generation.

GraphRAG: the vector search's top chunks, plus the chunks behind relation edges found by walking
1 to 2 hops from the entities the question names (or, when it names none, the top chunks' entities).
"""

import asyncio
import re
from dataclasses import dataclass
from math import isfinite

from app.graph_schema import entity_key
from app.models import Models
from app.repositories.document_db import DocumentDB, DocumentStatus
from app.repositories.graph_store import GraphStore
from app.repositories.vector_store import SearchResult, VectorStore
from app.schemas.query import AnswerResponse
from app.services.generation import MAX_PASSAGES, MAX_QUESTION_CHARS, GraphHop, RetrievedPassage, generate_answer

SEED_CHUNKS = 3
# The vector score below picks which walked chunks are used, so walk widely
MAX_PATHS = 60
GRAPH_PASSAGE_SLOTS = 2
# A chunk found through the graph is used only if its score for the question is within this much cosine
# similarity of the weakest direct chunk, so the graph adds near misses, never
# unrelated text. On 5 test questions over the AI papers, on-topic linked chunks trailed the 8th direct
# chunk by 0.004 to 0.026 and off-topic ones by 0.050 to 0.161
GRAPH_SCORE_MARGIN = 0.03


class GroupNotFound(LookupError):
    """The group is missing or does not belong to the requesting account."""


def _usable_hits(hits: list[SearchResult], allowed: set[str]) -> list[SearchResult]:
    return [
        hit for hit in hits
        if hit.doc_id in allowed and hit.page >= 1 and hit.text.strip() and isfinite(hit.score)
    ]


@dataclass
class Retrieval:
    db: DocumentDB
    vectors: VectorStore
    graph: GraphStore
    models: Models

    async def retrieve(
        self, account: str, group_id: str, question: str, *, use_graph: bool = True,
    ) -> list[RetrievedPassage]:
        """Retrieve ranked chunks; the caller supplies the authenticated account ID."""
        question = question.strip()
        if not 1 <= len(question) <= MAX_QUESTION_CHARS:
            raise ValueError(f"Question must be 1–{MAX_QUESTION_CHARS} characters.")
        group = await self.db.get_group(group_id, account)
        if group is None:
            raise GroupNotFound("Group not found.")
        members = set(group.document_ids)
        doc_ids = [doc_id for doc_id in await self.db.ready_ids(account, group.document_ids) if doc_id in members]
        if not doc_ids:
            return []

        (query_vector,) = await self.models.embed(question)
        direct = _usable_hits(
            await self.vectors.search(query_vector, account, doc_ids, MAX_PASSAGES), set(doc_ids),
        )
        if not direct:
            return []

        linked = []
        via: dict[tuple[str, str], GraphHop] = {}
        if use_graph:
            seeds = await self._seeds(account, doc_ids, question, direct)
            for path in await self.graph.traverse(account, doc_ids, seeds, hops=2, limit=MAX_PATHS):
                hop = GraphHop.model_validate(path)
                # Paths come ranked, those joining two seeds or linking papers first, so each chunk keeps the
                # best path that reached it
                # A chunk's path ends at the chunk's own edge; hops past it didn't lead to the chunk
                for i, rel in enumerate(hop.rels):
                    via.setdefault((rel.doc_id, rel.chunk_id), GraphHop(nodes=hop.nodes[: i + 2], rels=hop.rels[: i + 1]))
            if via:
                # Rank the walked chunks the vector search missed by the question, and keep the best for the
                # graph slots. Direct hits are left out: they scored highest, so they took both slots and the
                # graph added nothing
                found = {(hit.doc_id, hit.chunk_id) for hit in direct}
                floor = min(hit.score for hit in direct) - GRAPH_SCORE_MARGIN
                linked = [
                    hit for hit in _usable_hits(await self.vectors.search(
                        query_vector, account, doc_ids, GRAPH_PASSAGE_SLOTS,
                        chunk_ids=[chunk for doc, chunk in via if (doc, chunk) not in found],
                    ), set(doc_ids))
                    if hit.score >= floor
                ]

        # Use library titles and discard papers that stopped being ready during retrieval.
        ids = {hit.doc_id for hit in direct + linked}
        documents = await asyncio.gather(*(self.db.get(doc_id, account) for doc_id in ids))
        names = {doc.id: doc.name for doc in documents if doc is not None and doc.status == DocumentStatus.READY}
        direct_passages = []
        graph_passages = []
        # Every passage the walk reached carries its path, including vector hits, so a cited one shows its
        # path; only chunks the graph brought in count as graph sources
        seen = set()
        for hit, origin in [(hit, "graph") for hit in linked] + [(hit, "vector") for hit in direct]:
            key = (hit.doc_id, hit.chunk_id)
            if key in seen or hit.doc_id not in names:
                continue
            (graph_passages if origin == "graph" else direct_passages).append(RetrievedPassage(
                doc_id=hit.doc_id, doc_name=names[hit.doc_id], chunk_id=hit.chunk_id,
                page=hit.page, text=hit.text, via=via.get(key), origin=origin,
            ))
            seen.add(key)
        # Reserve space for graph discoveries or a full vector result would
        # crowd them out. Keep the best direct hits first in the prompt.
        return (
            direct_passages[:2] + graph_passages[:GRAPH_PASSAGE_SLOTS] + direct_passages[2:]
        )[:MAX_PASSAGES]

    async def _seeds(self, account: str, doc_ids: list[str], question: str, direct: list[SearchResult]) -> list[str]:
        # The entities named in the question: the full-text index finds candidates sharing a word, and a
        # candidate counts only when its whole name appears in the question, so "BERT" doesn't match "RoBERTa"
        def words(text: str) -> str:
            return " " + " ".join(re.findall(r"\w+", entity_key(text))) + " "
        asked = words(question)
        named = [
            row["id"] for row in await self.graph.entities_named(account, doc_ids, question)
            if words(row["key"]).strip() and words(row["key"]) in asked
        ]
        if named:
            return named
        top = [hit.chunk_id for hit in direct[:SEED_CHUNKS]]
        return await self.graph.chunk_entities(account, doc_ids, top)

    async def answer(
        self, account: str, group_id: str, question: str, *, use_graph: bool = True,
    ) -> AnswerResponse:
        """Run retrieval and generation, without invoking or waiting on ingestion."""
        passages = await self.retrieve(account, group_id, question, use_graph=use_graph)
        return await generate_answer(self.models, question, passages)
