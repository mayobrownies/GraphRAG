from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.auth import current_user
from app.core.config import Settings, get_settings
from app.core.deps import get_document_db, get_graph_store, get_models, get_vector_store
from app.main import app
from app.repositories.document_db import DocumentStatus
from app.repositories.vector_store import SearchResult
from app.schemas.auth import User

BODY = {"group_id": "trials", "question": "How long was the follow-up?"}


@pytest.fixture
def backends(monkeypatch):
    db, vectors, graph, models = (AsyncMock() for _ in range(4))
    db.get_group.return_value = SimpleNamespace(document_ids=["seed", "follow-up", "pending"])
    db.ready_ids.return_value = ["seed", "follow-up"]
    db.get.side_effect = lambda doc_id, owner: SimpleNamespace(
        id=doc_id, name=f"{doc_id}.pdf", status=DocumentStatus.READY,
    )
    vectors.search.side_effect = [
        [SearchResult("point-a", 0.9, "seed", "chunk-a", 1, "The trial began in March.")],
        [SearchResult("point-b", 0.8, "follow-up", "chunk-b", 7, "Follow-up lasted 12 weeks.")],
    ]
    graph.neighbors.return_value = [{"seed": "seed", "doc_id": "follow-up", "weight": 0.8}]
    models.embed.return_value = [[1.0, 0.0]]
    models.chat.return_value = (
        '{"support":"full","claims":[{"text":"Follow-up lasted 12 weeks.","evidence_ids":["E2"]}]}'
    )
    monkeypatch.setattr(app, "dependency_overrides", {
        get_settings: lambda: Settings(_env_file=None, supabase_jwks_url="https://example.test/jwks"),
        current_user: lambda: User(id="alice"),
        get_document_db: lambda: db,
        get_vector_store: lambda: vectors,
        get_graph_store: lambda: graph,
        get_models: lambda: models,
    })
    return db, vectors, graph, models


async def ask(body=BODY):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.post("/api/query", json=body)


async def test_query_returns_page_citation_and_graph_path_for_the_signed_in_user(backends):
    db, vectors, graph, models = backends
    response = await ask()
    assert response.status_code == 200
    result = response.json()
    assert result["answer"] == "Follow-up lasted 12 weeks. [1]"
    assert result["sources"] == [{
        "doc_id": "follow-up", "doc_name": "follow-up.pdf", "chunk_id": "chunk-b",
        "page": 7, "origin": "graph", "snippet": "Follow-up lasted 12 weeks.",
    }]
    assert result["graph"]["paths"][0]["nodes"] == ["seed", "follow-up"]
    db.get_group.assert_awaited_once_with("trials", "alice")
    assert [call.args[1:3] for call in vectors.search.await_args_list] == [
        ("alice", ["seed", "follow-up"]), ("alice", ["follow-up"]),
    ]
    graph.neighbors.assert_awaited_once()
    models.chat.assert_awaited_once()


async def test_query_requires_authentication(backends):
    db, _, _, _ = backends
    del app.dependency_overrides[current_user]
    assert (await ask()).status_code == 401
    db.get_group.assert_not_called()


async def test_query_hides_inaccessible_groups(backends):
    db, vectors, _, models = backends
    db.get_group.return_value = None
    assert (await ask()).status_code == 404
    vectors.search.assert_not_called()
    models.embed.assert_not_called()


async def test_query_with_no_ready_papers_returns_no_context(backends):
    db, vectors, _, models = backends
    db.ready_ids.return_value = []
    response = await ask()
    assert response.status_code == 200
    assert response.json()["no_context"] and response.json()["sources"] == []
    vectors.search.assert_not_called()
    models.chat.assert_not_called()


@pytest.mark.parametrize("body", [{**BODY, "question": "  "}, {**BODY, "account": "bob"}])
async def test_query_rejects_blank_questions_and_client_account_overrides(backends, body):
    db, _, _, _ = backends
    assert (await ask(body)).status_code == 422
    db.get_group.assert_not_called()


async def test_query_reports_a_bad_model_response_without_returning_uncited_text(backends):
    _, _, _, models = backends
    models.chat.return_value = "An uncited guess"
    response = await ask()
    assert response.status_code == 502
    assert "An uncited guess" not in response.text
