"""
On startup: graph_store creates the Neo4j constraints, vector_store makes sure the Qdrant collection exists,
and document_db marks any document stuck in 'processing' from a crash as 'failed' so the user can retry it
One JobManager runs ingestion jobs; on shutdown it stops them before the Supabase client closes
Set up logging and register the error handlers from errors.py
CORS: allow only the origins in config (CORS_ORIGINS)
Register the documents, groups and query routers under the /api prefix (nginx forwards /api/ to the backend)
GET /health returns {"status": "ok"} for Render's health check (or which ever service we end up using)
"""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from langgraph.checkpoint.memory import InMemorySaver
from qdrant_client import AsyncQdrantClient
from supabase import acreate_client

from app.core.config import get_settings
from app.models import Models
from app.repositories.document_db import DocumentDB
from app.repositories.document_store import DocumentStore
from app.repositories.vector_store import VectorStore
from app.services.ingestion import Ingestion
from app.services.jobs import JobManager
from app.repositories.graph_store import GraphStore
from app.routers import documents, groups, query

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    # Only this app's loggers use LOG_LEVEL; libraries stay at WARNING so request logs don't flood the output
    logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("app").setLevel(settings.log_level.upper())
    missing = [
        name
        for name in (
            "supabase_url", "supabase_secret_key", "supabase_storage_bucket",
            "neo4j_uri", "neo4j_username", "neo4j_password",
            "qdrant_url",
            "ollama_base_url", "ollama_llm_model", "ollama_embed_model",
        )
        if not getattr(settings, name)
    ]
    if missing:
        raise RuntimeError(f"Missing settings: {', '.join(name.upper() for name in missing)}")

    # The secret key bypasses RLS; DocumentDB._select enforces who can see what
    supabase = await acreate_client(settings.supabase_url, settings.supabase_secret_key)
    app.state.document_db = DocumentDB(supabase)
    app.state.document_store = DocumentStore(supabase, settings.supabase_storage_bucket)
    app.state.jobs = JobManager()
    # InMemorySaver: chat history is lost on restart and is per process, like JobManager
    app.state.models = Models.create(
        settings.ollama_base_url,
        settings.ollama_llm_model,
        settings.ollama_embed_model,
        settings.ollama_embed_dimensions,
        InMemorySaver(),
    )

    app.state.graph_store = GraphStore.connect(
        settings.neo4j_uri, settings.neo4j_username, settings.neo4j_password, settings.neo4j_database or "neo4j"
    )
    await app.state.graph_store.create_constraints()

    # Local Qdrant has no API key; compose sets it to "", which the client must receive as None
    qdrant = AsyncQdrantClient(url=settings.qdrant_url, api_key=settings.qdrant_api_key or None)
    app.state.vector_store = VectorStore(qdrant, settings.qdrant_collection)
    await app.state.vector_store.create_collection(settings.ollama_embed_dimensions)

    app.state.ingestion = Ingestion(
        app.state.document_db,
        app.state.document_store,
        app.state.vector_store,
        app.state.graph_store,
        app.state.models,
        settings.embed_batch_size,
    )

    # No job survives a restart, so anything still 'processing' has stopped
    stuck = await app.state.document_db.fail_stuck()
    if stuck:
        logger.warning("Marked %d interrupted document(s) as failed", stuck)

    yield

    # Jobs first: a stopping job may still update its document's status through Supabase
    await app.state.jobs.shutdown()
    await qdrant.close()
    await app.state.graph_store.close()
    await supabase.postgrest.aclose()


app = FastAPI(lifespan=lifespan)

# The frontend sends a Bearer token, not cookies, so credentials aren't needed
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().cors_origin_list,
    allow_methods=["*"],
    allow_headers=["Authorization", "Content-Type"],
)

app.include_router(documents.router, prefix="/api")
app.include_router(groups.router, prefix="/api")
app.include_router(query.router, prefix="/api")


@app.get("/health")
def health():
    return {"status": "ok"}
