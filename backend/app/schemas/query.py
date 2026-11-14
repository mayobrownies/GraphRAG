"""Answer payload shared by the query and benchmark routes."""

from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.groups import PaperEdge, PaperGraph

Support = Literal["full", "partial", "none"]
SourceOrigin = Literal["vector", "graph"]


class AnswerSource(BaseModel):
    chunk_id: str
    doc_id: str
    doc_name: str
    page: int = Field(ge=1)
    origin: SourceOrigin
    snippet: str


class PaperPath(BaseModel):
    nodes: list[str]
    rels: list[PaperEdge]


class AnswerGraph(PaperGraph):
    paths: list[PaperPath]


class AnswerResponse(BaseModel):
    answer: str
    support: Support
    no_context: bool
    sources: list[AnswerSource]
    graph: AnswerGraph
