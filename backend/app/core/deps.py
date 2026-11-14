"""
FastAPI dependencies that hand routes the repositories created at startup (main.py lifespan stores them on app.state)
Tests replace these with fakes through app.dependency_overrides
"""

from fastapi import Request

from app.models import Models
from app.repositories.document_db import DocumentDB
from app.repositories.document_store import DocumentStore
from app.repositories.vector_store import VectorStore
from app.services.ingestion import Ingestion
from app.services.jobs import JobManager
from app.repositories.graph_store import GraphStore


def get_document_db(request: Request) -> DocumentDB:
    return request.app.state.document_db


def get_document_store(request: Request) -> DocumentStore:
    return request.app.state.document_store


def get_jobs(request: Request) -> JobManager:
    return request.app.state.jobs
def get_graph_store(request: Request) -> GraphStore:
    return request.app.state.graph_store


def get_models(request: Request) -> Models:
    return request.app.state.models


def get_vector_store(request: Request) -> VectorStore:
    return request.app.state.vector_store


def get_ingestion(request: Request) -> Ingestion:
    return request.app.state.ingestion
