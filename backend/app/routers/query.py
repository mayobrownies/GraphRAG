"""Answer questions over the ready papers in an authenticated user's group."""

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
from app.schemas.query import AnswerResponse
from app.services.generation import MAX_QUESTION_CHARS, InvalidGenerationResponse
from app.services.retrieval import GroupNotFound, Retrieval

router = APIRouter(tags=["query"])


class QueryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    group_id: str
    question: Annotated[str, StringConstraints(
        strip_whitespace=True, min_length=1, max_length=MAX_QUESTION_CHARS,
    )]


@router.post("/query")
async def query_group(
    body: QueryRequest,
    user: User = Depends(current_user),
    db: DocumentDB = Depends(get_document_db),
    vectors: VectorStore = Depends(get_vector_store),
    graph: GraphStore = Depends(get_graph_store),
    models: Models = Depends(get_models),
) -> AnswerResponse:
    try:
        return await Retrieval(db, vectors, graph, models).answer(user.id, body.group_id, body.question)
    except GroupNotFound as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Group not found") from error
    except InvalidGenerationResponse as error:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Could not generate a cited answer. Try again.") from error
