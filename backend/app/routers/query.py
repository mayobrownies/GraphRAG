"""Answer questions over the ready papers in an authenticated user's group."""

from time import perf_counter
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, StringConstraints

from app.core.auth import current_user
from app.core.deps import get_document_db, get_graph_store, get_models, get_vector_store
from app.models import Models
from app.repositories.document_db import DocumentDB
from app.repositories.graph_store import GraphStore
from app.repositories.vector_store import VectorStore
from app.schemas.auth import User
from app.schemas.query import AnswerResponse, BenchmarkResponse, TimedAnswer
from app.services.generation import MAX_QUESTION_CHARS, InvalidGenerationResponse
from app.services.retrieval import GroupNotFound, Retrieval

router = APIRouter(tags=["query"])


class QueryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    group_id: str
    question: Annotated[str, StringConstraints(
        strip_whitespace=True, min_length=1, max_length=MAX_QUESTION_CHARS,
    )]


async def run_answer(retrieval: Retrieval, user: User, body: QueryRequest, *, use_graph: bool = True) -> AnswerResponse:
    try:
        return await retrieval.answer(user.id, body.group_id, body.question, use_graph=use_graph)
    except GroupNotFound as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Group not found") from error
    except InvalidGenerationResponse as error:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Could not generate a cited answer. Try again.") from error


@router.post("/query")
async def query_group(
    body: QueryRequest,
    user: User = Depends(current_user),
    db: DocumentDB = Depends(get_document_db),
    vectors: VectorStore = Depends(get_vector_store),
    graph: GraphStore = Depends(get_graph_store),
    models: Models = Depends(get_models),
) -> AnswerResponse:
    return await run_answer(Retrieval(db, vectors, graph, models), user, body)


@router.post("/benchmark")
async def benchmark_group(
    body: QueryRequest,
    user: User = Depends(current_user),
    db: DocumentDB = Depends(get_document_db),
    vectors: VectorStore = Depends(get_vector_store),
    graph: GraphStore = Depends(get_graph_store),
    models: Models = Depends(get_models),
) -> BenchmarkResponse:
    retrieval = Retrieval(db, vectors, graph, models)

    async def timed_answer(use_graph: bool) -> TimedAnswer:
        start = perf_counter()
        result = await run_answer(retrieval, user, body, use_graph=use_graph)
        return TimedAnswer(**result.model_dump(), latency_ms=round((perf_counter() - start) * 1000))

    # Run sequentially so the two model requests do not compete for GPU memory.
    standard = await timed_answer(False)
    graph_answer = await timed_answer(True)
    return BenchmarkResponse(standard=standard, graph=graph_answer)
