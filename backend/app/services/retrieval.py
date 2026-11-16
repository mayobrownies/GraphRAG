"""Retrieve evidence from one owned group and pass it to answer generation."""

import asyncio
from dataclasses import dataclass
from math import isfinite

from app.models import Models
from app.repositories.document_db import DocumentDB, DocumentStatus
from app.repositories.graph_store import GraphStore
from app.repositories.vector_store import SearchResult, VectorStore
from app.schemas.groups import PaperNode
from app.schemas.query import AnswerResponse
from app.services.generation import MAX_PASSAGES, MAX_QUESTION_CHARS, GraphHop, RetrievedPassage, generate_answer

MAX_SEEDS = 3
# Each starting paper's strongest links to follow. Every paper in a small group is usually linked to
# every other, so following more than the strongest 2 reaches almost the whole group
NEIGHBORS_PER_SEED = 2
GRAPH_PASSAGE_SLOTS = 2
# A chunk found through a link is used only if its score for the question is within this much cosine
# similarity of the weakest direct chunk, so the graph adds near misses from linked papers, never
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
        paths: dict[str, tuple[str, float]] = {}
        if use_graph:
            seed_ids = list(dict.fromkeys(hit.doc_id for hit in direct))[:MAX_SEEDS]
            direct_docs = {hit.doc_id for hit in direct}
            ready = set(doc_ids)
            for link in await self.graph.neighbors(doc_ids, seed_ids, per_paper=NEIGHBORS_PER_SEED):
                target, seed, weight = link["doc_id"], link["seed"], link["weight"]
                if target not in ready or target in direct_docs or seed not in seed_ids or not -1 <= weight <= 1:
                    continue
                # Use the strongest actual path if more than one seed found this paper.
                if target not in paths or weight > paths[target][1]:
                    paths[target] = (seed, weight)
            if paths:
                floor = min(hit.score for hit in direct) - GRAPH_SCORE_MARGIN
                linked = [
                    hit for hit in _usable_hits(
                        await self.vectors.search(query_vector, account, list(paths), MAX_PASSAGES), set(paths),
                    )
                    if hit.score >= floor
                ]

        # Use library titles and discard papers that stopped being ready during retrieval.
        ids = {hit.doc_id for hit in direct + linked}
        documents = await asyncio.gather(*(self.db.get(doc_id, account) for doc_id in ids))
        names = {doc.id: doc.name for doc in documents if doc is not None and doc.status == DocumentStatus.READY}
        direct_passages = []
        graph_passages = []
        seen = set()
        for hit in direct + linked:
            key = (hit.doc_id, hit.chunk_id)
            if key in seen or hit.doc_id not in names:
                continue
            via = None
            if hit.doc_id in paths:
                seed, weight = paths[hit.doc_id]
                if seed not in names:
                    continue
                via = GraphHop(seed=PaperNode(doc_id=seed, name=names[seed]), weight=weight)
            (graph_passages if via else direct_passages).append(RetrievedPassage(
                doc_id=hit.doc_id, doc_name=names[hit.doc_id], chunk_id=hit.chunk_id,
                page=hit.page, text=hit.text, via=via,
            ))
            seen.add(key)
        # The first search already ranks all eligible papers by vector score.
        # Reserve space for graph discoveries or a full vector result would
        # crowd them out. Keep the best direct hits first in the prompt.
        return (
            direct_passages[:2] + graph_passages[:GRAPH_PASSAGE_SLOTS] + direct_passages[2:]
        )[:MAX_PASSAGES]

    async def answer(
        self, account: str, group_id: str, question: str, *, use_graph: bool = True,
    ) -> AnswerResponse:
        """Run retrieval and generation, without invoking or waiting on ingestion."""
        passages = await self.retrieve(account, group_id, question, use_graph=use_graph)
        return await generate_answer(self.models, question, passages)
