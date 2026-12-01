"""Answer payload shared by the query and benchmark routes."""

from typing import Literal

from pydantic import BaseModel, Field

Support = Literal["full", "partial", "none"]
SourceOrigin = Literal["vector", "graph"]


class AnswerSource(BaseModel):
    chunk_id: str
    doc_id: str
    doc_name: str
    page: int = Field(ge=1)
    origin: SourceOrigin
    snippet: str


class EntityNode(BaseModel):
    id: str
    name: str
    type: str


class EntityEdge(BaseModel):
    # A relation from one chunk, so the edge can be checked against the page it came from
    source: str
    target: str
    relation: str
    doc_id: str
    chunk_id: str
    page: int = Field(ge=1)


class EntityPath(BaseModel):
    # Entity ids in walk order, and the edges walked between them
    nodes: list[str]
    rels: list[EntityEdge]


class AnswerGraph(BaseModel):
    nodes: list[EntityNode]
    edges: list[EntityEdge]
    paths: list[EntityPath]


class AnswerResponse(BaseModel):
    answer: str
    support: Support
    no_context: bool
    sources: list[AnswerSource]
    graph: AnswerGraph


class TimedAnswer(AnswerResponse):
    latency_ms: int = Field(ge=0)


class BenchmarkResponse(BaseModel):
    standard: TimedAnswer
    graph: TimedAnswer
