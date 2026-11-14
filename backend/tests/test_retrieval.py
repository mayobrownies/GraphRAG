import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from qdrant_client import AsyncQdrantClient

from app.models import Models
from app.repositories.document_db import DocumentDB, DocumentStatus
from app.repositories.graph_store import GraphStore
from app.repositories.vector_store import ChunkVector, VectorStore
from app.services.retrieval import GroupNotFound, Retrieval


def setup(ready):
    db = AsyncMock(spec=DocumentDB)
    db.get_group.return_value = SimpleNamespace(document_ids=["seed", "neighbor", "pending"])
    db.ready_ids.return_value = ready
    db.get.side_effect = lambda doc_id, _: SimpleNamespace(
        id=doc_id, name=f"Library title: {doc_id}", status=DocumentStatus.READY,
    )
    models = AsyncMock(spec=Models)
    models.embed.return_value = [[1.0, 0.0]]
    graph = AsyncMock(spec=GraphStore)
    return db, models, graph


async def test_missing_group_stops_before_any_search_or_model_call():
    db, models, graph = setup([])
    db.get_group.return_value = None
    vectors = AsyncMock(spec=VectorStore)
    with pytest.raises(GroupNotFound, match="Group not found"):
        await Retrieval(db, vectors, graph, models).answer("alice", "other-group", "What did they find?")
    db.get_group.assert_awaited_once_with("other-group", "alice")
    db.ready_ids.assert_not_called()
    vectors.search.assert_not_called()
    models.embed.assert_not_called()
    models.chat.assert_not_called()


async def test_empty_ready_set_returns_no_answer_without_calling_model_or_stores():
    db, models, graph = setup([])
    vectors = AsyncMock(spec=VectorStore)
    result = await Retrieval(db, vectors, graph, models).answer("alice", "group", "What did they find?")
    assert result.no_context and not result.sources
    db.ready_ids.assert_awaited_once_with("alice", ["seed", "neighbor", "pending"])
    vectors.search.assert_not_called()
    graph.neighbors.assert_not_called()
    models.embed.assert_not_called()
    models.chat.assert_not_called()


@pytest.mark.parametrize("use_graph", [False, True])
async def test_indexed_passages_reach_generation_with_group_and_account_filters(use_graph):
    db, models, graph = setup(["seed", "neighbor"])
    graph.neighbors.return_value = [
        {"seed": "seed", "doc_id": "outside", "weight": 1.0},
        {"seed": "seed", "doc_id": "pending", "weight": 1.0},
        {"seed": "seed", "doc_id": "neighbor", "weight": 0.8},
    ]
    # Fill the first search with seed chunks so the neighbor can only come
    # from the second search. The other owner's vectors rank higher.
    client = AsyncQdrantClient(location=":memory:")
    vectors = VectorStore(client, "passages")
    try:
        await vectors.create_collection(2)
        await vectors.insert([
            *[ChunkVector("seed", f"s{i}", "alice", 2, "The trial included adults.", [0.8, 0.6])
              for i in range(8)],
            ChunkVector("neighbor", "n1", "alice", 7, "Follow-up was 12 weeks.", [0.6, 0.8]),
            ChunkVector("neighbor", "foreign", "bob", 1, "Foreign owner text", [1.0, 0.0]),
            ChunkVector("pending", "p1", "alice", 1, "Processing paper", [1.0, 0.0]),
            ChunkVector("outside", "x1", "alice", 1, "Outside group", [1.0, 0.0]),
        ])
        async def chat(prompt, schema=None):
            payload = json.loads(prompt[prompt.index('{"question"'):])
            rows = payload["passages"]
            assert {row["paper"] for row in rows} == (
                {"Library title: seed", "Library title: neighbor"} if use_graph else {"Library title: seed"}
            )
            assert len(rows) == 8
            selected = next(row for row in rows if row["paper"] == "Library title: neighbor") if use_graph else rows[0]
            return json.dumps({
                "support": "full",
                "claims": [{"text": selected["text"], "evidence_ids": [selected["id"]]}],
            })

        models.chat.side_effect = chat
        result = await Retrieval(db, vectors, graph, models).answer(
            "alice", "group", "What did they find?", use_graph=use_graph,
        )
        models.embed.assert_awaited_once_with("What did they find?")
        assert not result.no_context and len(result.sources) == 1
        source = result.sources[0]
        if use_graph:
            assert (source.doc_id, source.chunk_id, source.page, source.origin) == ("neighbor", "n1", 7, "graph")
            assert [path.nodes for path in result.graph.paths] == [["seed", "neighbor"]]
            graph.neighbors.assert_awaited_once_with(["seed", "neighbor"], ["seed"], per_paper=3)
        else:
            assert (source.doc_id, source.page, source.origin) == ("seed", 2, "vector")
            assert result.graph.paths == []
            graph.neighbors.assert_not_called()
    finally:
        await client.close()
