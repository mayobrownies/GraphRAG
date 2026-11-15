# KG RAG Engine

A GraphRAG engine for research papers (PDFs). It answers a question from the papers in one group, cites each claim by paper and page, and shows the graph path it used. Each paper is one `Paper` node in Neo4j, linked to the user's other papers by undirected `ASSOCIATED_WITH` edges weighted by the cosine similarity of their paper embeddings. Chunk embeddings are stored in Qdrant, the original PDFs in Supabase Storage, and document metadata, processing state, and groups in Supabase Postgres.

Each user has a **library** of the PDFs they uploaded, and **groups** of library papers (for example, one group for medical research and one for AI research). The frontend has three tabs:

- **Workspace:** upload PDFs, follow their indexing progress, and ask a question over the active group.
- **Graph Explorer:** create, rename, and delete groups, tick library papers to put them in the active group, and view that group's paper graph.
- **Benchmarks:** run one question through Standard RAG and GraphRAG over the active group and show both answers side by side.

Models run on Ollama: `qwen3.5:0.8b` for chat and `qwen3-embedding:0.6b` for embeddings, at 1,024 dimensions.

## Ingestion

`POST /api/documents` accepts a PDF of at most `MAX_UPLOAD_MB` (20 MB) that starts with `%PDF-`. Anything larger returns 413, and anything else returns 415. The sha256 of the file detects duplicates: a PDF already in the user's library returns 409 with the existing document, and `override=true` re-indexes that document instead. A new PDF is stored at `{owner_id}/{doc_id}.pdf`, recorded as `processing`, and handed to a background job.

The job (`services/ingestion.py`) runs these steps, and writes each step to the document's `stage` so the Workspace can show progress:

1. **Reading PDF:** `pypdf` extracts the text of each page. Each page is split into chunks of at most `CHUNK_MAX_CHARS` (2,000) characters, so a chunk never crosses a page and always cites one page number.
2. **Embedding chunks:** chunks are embedded in batches of `EMBED_BATCH_SIZE` (16).
3. **Saving chunks:** the document's old Qdrant points are deleted, and the new chunk vectors are inserted.
4. **Linking paper:** the paper embedding is the average of its chunk vectors. `graph_store.add_paper` links it to every other active paper of the same user whose similarity is at least 0.3.
5. The document is marked `ready`. This is written last, so retrieval never sees a half-indexed paper.

A failed job removes its partial vectors and graph entry and marks the document `failed`. The `error` field holds the parser's message for an empty, damaged, password-protected, or image-only PDF, and "Indexing failed. Try again." for anything else.

`services/jobs.py` runs one job per document. Upload with `override`, retry, and replace each start a new job, and starting a new job for a document cancels the old one and waits for it to stop. Jobs check for cancellation before every write, so a deleted or replaced document is never written to. Jobs live in memory, so the backend must run as one process (uvicorn without `--workers`). On startup, any document still marked `processing` is marked `failed`.

Deleting a document cancels its job, then removes its vectors, its graph entry, its PDF, and finally its row, which also removes it from every group.

## Answering

`POST /api/query` takes `{group_id, question}`, with a question of 1 to 2,000 characters. Retrieval (`services/retrieval.py`) runs over the group's `ready` papers only:

1. The question is embedded, and Qdrant returns the 8 closest chunks from those papers.
2. The first 3 distinct papers among those chunks become seeds. `graph_store.neighbors` returns the 3 strongest links of each seed.
3. Linked papers that the first search did not reach get a second vector search.
4. The prompt holds at most 8 passages: the 2 best direct chunks, up to 2 chunks found through the graph, then the remaining direct chunks.

Generation (`services/generation.py`) sends the passages to the chat model as JSON, with each snippet capped at 1,800 characters and the evidence capped at 12,000 characters. The model returns claims, each with the evidence IDs that support it. The backend numbers the citations itself and drops any claim that cites an unknown ID, which lowers `support` to `partial`. With no usable passages, the model is not called and the answer says the papers do not hold enough evidence. A model reply that is not valid JSON returns 502.

The response holds `answer`, `support` (`full`, `partial`, or `none`), `no_context`, `sources` (paper, page, snippet, and whether the chunk came from vector search or a graph link), and `graph` (the paper links that cited passages came through).

## API

All routes need a Supabase access token as `Authorization: Bearer <token>`. A user can only see or change their own documents and groups; anything else is a 404.

| Endpoint | Does |
| --- | --- |
| `POST /api/documents` (multipart `file`, `override`) | Upload a PDF and start indexing (202) |
| `GET /api/documents?status=&search=&limit=50&cursor=` | The user's library, newest first, with `next_cursor` for the next page |
| `GET /api/documents/{id}` | One document with its `status`, `stage`, and `error` |
| `POST /api/documents/{id}/retry` | Re-index a `failed` document (202); any other status returns 409 |
| `PUT /api/documents/{id}` (multipart `file`) | Replace the PDF under the same id, keeping its group memberships, and re-index it (202). Returns 409 if another of the user's documents is the same file. If storage fails, the old file stays and the document is marked `failed` |
| `DELETE /api/documents/{id}` | Delete a document from the library (204) |
| `GET /api/documents/{id}/download` | A signed URL to the PDF, valid for `SIGNED_URL_EXPIRES_S` (300) seconds |
| `GET /api/groups` | The user's groups, oldest first, each with `document_ids` |
| `POST /api/groups` `{name}` | Create a group (201) |
| `PATCH /api/groups/{id}` `{name}` | Rename a group |
| `DELETE /api/groups/{id}` | Delete a group (204) |
| `PUT /api/groups/{id}/documents/{doc_id}` | Add a library paper; adding twice is harmless |
| `DELETE /api/groups/{id}/documents/{doc_id}` | Remove a paper from the group |
| `GET /api/groups/{id}/graph?search=&limit=50&per_paper=5` | The group's `ready` papers and their strongest links: `{nodes: [{doc_id, name}], edges: [{source, target, weight}]}` |
| `POST /api/query` `{group_id, question}` | A cited answer from the group's papers |
| `GET /health` | `{"status": "ok"}`, outside `/api` and without a token |

## Groups

- Every user has at least one group. `GET /api/groups` creates an empty "Group 1" when the user has none, including after they delete their last group.
- Group names are trimmed, 1 to 100 characters, and unique per user (409 otherwise).
- A library paper can be in any number of groups. Any paper can be added, but only `ready` papers appear in the graph and in answers.
- Removing a paper from a group keeps it in the library. Deleting a group keeps its papers.

## Paper graph

Defined in `backend/app/graph_schema.py` and `backend/app/repositories/graph_store.py`.

- `(:Paper {doc_id, account, name, search_name, embedding, revision, active})`, one node per document. A constraint keeps `doc_id` unique.
- `(:Paper)-[:ASSOCIATED_WITH {weight}]->(:Paper)`: `weight` is the cosine similarity, in [-1, 1]. An edge is stored only if `weight >= MIN_WEIGHT` (0.3). Edges are written in one direction and always read as undirected.
- `begin_document(account, doc_id)` starts a new revision. It clears the old embedding and edges and returns the revision number.
- `add_paper(account, revision, paper)` stores the embedding and links the paper to every other active paper of the same account. It raises `StaleGraphWrite` if the revision has been replaced or deleted in the meantime, so an old job cannot write.
- `delete_document` leaves a tombstone (`active=false`), so a late job cannot bring the paper back.
- Each account's writes take that account's `PaperGraphLock` node, so papers added at the same time still get linked to each other.
- `graph(doc_ids, text, limit, per_paper)` returns the selected papers whose name contains `text`, plus each paper's `per_paper` strongest edges among them. `neighbors(doc_ids, seed_ids, per_paper)` returns each seed's strongest links. Reads trust the `doc_ids` they are given, so callers pass only ids that are authorized and `ready` (`document_db.ready_ids`).

Groups live only in Postgres, and the graph does not know about them: a group's graph is `graph()` over the group's ready papers.

Qdrant chunk payloads hold `doc_id`, `chunk_id`, `page`, `account`, and `text`. Every search filters by `doc_id`.

## Data model (Supabase)

`supabase/schema.sql` can be run more than once. It creates:

- `profiles`: one row per account, with an optional unique username of 3 to 30 characters.
- `documents`: the library. `owner_id`, `name`, `sha256`, `storage_path`, `status` (`processing`, `ready`, or `failed`), `stage`, `error`, and timestamps. The pair `(owner_id, sha256)` is unique.
- `groups`: `owner_id`, `name`, and timestamps. The pair `(owner_id, name)` is unique.
- `group_documents`: `(group_id, document_id, owner_id, added_at)`. Composite foreign keys on `(id, owner_id)` to both tables mean a group can only hold its owner's papers. Deleting a paper or a group cascades here.
- Row level security on every table. The backend uses the secret key, which bypasses RLS, so `DocumentDB` filters every query by owner itself.

## Layout

    backend/    FastAPI app, tests, and scripts
    frontend/   React 18, Vite, and Cytoscape UI; served by nginx in Docker and by Netlify in deployment
    supabase/   schema.sql
    corpus/     local test PDFs (git-ignored)
    docs/       SRS and SDD (.docx)
    .github/    CI workflows
    docker-compose.yaml, docker-compose.gpu.yaml, render.yaml, netlify.toml

The backend is layered as routers, then services, then repositories:

    backend/app/
      main.py          startup (Supabase, Neo4j, Qdrant, models, job manager), CORS, routers, /health
      models.py        chat (LangChain agent, with checkpointer memory when given a thread_id) and embed (Ollama client)
      graph_schema.py  Paper input type, name normalization, MIN_WEIGHT
      core/            settings, auth (current_user), dependencies, errors
      schemas/         API shapes for auth, documents, groups, and query
      routers/         documents, groups, query
      services/        ingestion, jobs, pdf_parser, retrieval, generation
      repositories/    graph_store (Neo4j), vector_store (Qdrant), document_store (Supabase Storage), document_db (Supabase Postgres)
    backend/scripts/
      check_neo4j.py   connectivity check; --init-schema creates the constraints

Routers call services and never touch a datastore or the LLM directly. Each repository file covers one datastore.

## Configuration

Settings are read from the environment first, then from `ProjectCode/.env`, which is git-ignored (`backend/app/core/config.py`). Vite reads the `VITE_*` keys from the same file.

| Key | Used by |
| --- | --- |
| `APP_ENV`, `LOG_LEVEL`, `CORS_ORIGINS` (comma-separated) | backend |
| `NEO4J_URI`, `NEO4J_USERNAME`, `NEO4J_PASSWORD`, `NEO4J_DATABASE` | backend; `NEO4J_PASSWORD` also sets the password of the Docker Neo4j |
| `QDRANT_URL`, `QDRANT_API_KEY`, `QDRANT_COLLECTION` (default `graphrag_chunks`) | backend |
| `OLLAMA_BASE_URL`, `OLLAMA_LLM_MODEL`, `OLLAMA_EMBED_MODEL` | backend, `ollama-pull` |
| `SUPABASE_URL`, `SUPABASE_SECRET_KEY`, `SUPABASE_JWKS_URL`, `SUPABASE_STORAGE_BUCKET` | backend |
| `VITE_API_URL`, `VITE_SUPABASE_URL`, `VITE_SUPABASE_PUBLISHABLE_KEY` | frontend build |

The backend does not start without `SUPABASE_URL`, `SUPABASE_SECRET_KEY`, `SUPABASE_STORAGE_BUCKET`, `NEO4J_URI`, `NEO4J_USERNAME`, `NEO4J_PASSWORD`, `QDRANT_URL`, `OLLAMA_BASE_URL`, `OLLAMA_LLM_MODEL`, and `OLLAMA_EMBED_MODEL`.

Tuning values and their defaults: `MAX_UPLOAD_MB=20`, `CHUNK_MAX_CHARS=2000`, `EMBED_BATCH_SIZE=16`, `SIGNED_URL_EXPIRES_S=300`, and `OLLAMA_EMBED_DIMENSIONS=1024` (the maximum for `qwen3-embedding:0.6b`; the Qdrant collection is created with the same size).

## Setup

1. In the Supabase dashboard, open **SQL Editor**, paste the contents of `supabase/schema.sql`, and click **Run**.
2. Open **Storage**, click **New bucket**, leave **Public bucket** off, and name it to match `SUPABASE_STORAGE_BUCKET`.
3. Open **Authentication > Sign In / Providers**, enable **Google**, and enter the Google OAuth client ID and secret.
4. Open **Authentication > URL Configuration** and add `http://localhost:3000` to **Redirect URLs**.
5. Create `ProjectCode/.env`. Docker Compose points the backend at its own Neo4j, Qdrant, and Ollama containers, so only these keys need values for a local run:

   ```
   NEO4J_PASSWORD=<at least 8 characters>
   SUPABASE_URL=https://<project-ref>.supabase.co
   SUPABASE_SECRET_KEY=<Project Settings > API Keys > secret key>
   SUPABASE_JWKS_URL=https://<project-ref>.supabase.co/auth/v1/.well-known/jwks.json
   SUPABASE_STORAGE_BUCKET=<bucket name from step 2>
   OLLAMA_LLM_MODEL=qwen3.5:0.8b
   OLLAMA_EMBED_MODEL=qwen3-embedding:0.6b
   VITE_SUPABASE_URL=https://<project-ref>.supabase.co
   VITE_SUPABASE_PUBLISHABLE_KEY=<Project Settings > API Keys > publishable key>
   ```

6. Check whether Docker can reach an NVIDIA GPU:

   ```bash
   docker run --rm --gpus all --entrypoint nvidia-smi ollama/ollama:latest -L
   ```

   If this prints a line starting with `GPU 0`, add these lines to `.env` so Ollama runs on the GPU (`docker-compose.gpu.yaml`). If it prints an error, leave them out and Ollama runs on the CPU. These lines belong to one machine, so leave them out of any `.env` shared with the team.

   ```
   COMPOSE_PATH_SEPARATOR=:
   COMPOSE_FILE=docker-compose.yaml:docker-compose.gpu.yaml
   ```

7. Build and start the stack from `ProjectCode`:

   ```bash
   docker compose up --build -d
   ```

8. Follow the model download until both pulls finish and the container exits. This happens once; the models stay in the `ollama_data` volume.

   ```bash
   docker compose logs -f ollama-pull
   ```

9. Check that the backend is up. This prints `{"status":"ok"}`.

   ```bash
   curl http://localhost:8000/health
   ```

10. Open http://localhost:3000 and sign in with Google.

To see whether a loaded model is on the GPU, check the `PROCESSOR` column (`100% GPU` or `100% CPU`). A model loads on its first request and unloads after 5 minutes idle.

```bash
docker compose exec ollama ollama ps
```

The stack runs Neo4j on ports 7474 and 7687, Qdrant on 6333, Ollama on 11434, the backend on 8000, and the frontend on 3000. To stop it:

```bash
docker compose down
```

After pulling new code, rebuild the backend and frontend images:

```bash
docker compose up --build -d
```

## Development and tests

Start only the datastores and Ollama in Docker:

```bash
docker compose up -d neo4j qdrant ollama ollama-pull
```

Outside Docker, the backend reads its URLs from `.env`, so add these lines:

```
NEO4J_URI=bolt://localhost:7687
NEO4J_USERNAME=neo4j
NEO4J_DATABASE=neo4j
QDRANT_URL=http://localhost:6333
OLLAMA_BASE_URL=http://localhost:11434
```

Backend, from `ProjectCode/backend`:

```bash
python -m venv .venv
```

```bash
source .venv/bin/activate
```

On Windows PowerShell, activate with `.venv\Scripts\Activate.ps1` instead.

```bash
pip install -r requirements-dev.txt
```

```bash
uvicorn app.main:app --reload
```

```bash
pytest
```

```bash
python -m scripts.check_neo4j --init-schema
```

`uvicorn` serves the API on http://localhost:8000. `pytest` runs the unit tests and skips the live Neo4j tests. `check_neo4j` checks the Neo4j credentials in `.env`, and `--init-schema` also creates the constraints.

Frontend, from `ProjectCode/frontend`:

```bash
npm install
```

```bash
npm run dev
```

```bash
npm test
```

```bash
npm run lint
```

`npm run dev` serves the UI on http://localhost:3000 and forwards `/api` to http://localhost:8000. `npm test` runs vitest against mocked API responses, and `npm run lint` runs oxlint.

The live Neo4j tests run with `pytest -m integration` once `NEO4J_TEST_URI`, `NEO4J_TEST_USERNAME`, and `NEO4J_TEST_PASSWORD` are set (`NEO4J_TEST_DATABASE` is optional). They tag their data with a random prefix and delete it afterwards.

## CI

Work on a branch and open a pull request into `main`.

- `.github/workflows/ci.yml` runs on every pull request and on pushes to `main`: backend `pytest`, then frontend lint, tests, and build.
- `.github/workflows/neo4j.yml` runs the graph tests against a `neo4j:5.26-community` service on pull requests that touch `backend/`.

## Deployment

- **Backend:** Render (`render.yaml`), using Neo4j Aura and Qdrant Cloud. Secret keys are set in the Render dashboard.
- **Frontend:** Netlify (`netlify.toml`, Node 24). Set `VITE_API_URL` to the Render URL, plus `VITE_SUPABASE_URL` and `VITE_SUPABASE_PUBLISHABLE_KEY`. Add the Netlify URL to `CORS_ORIGINS` on Render and to the Supabase redirect URLs.

## Notes

- Chunks and questions must use the same embedding model (`OLLAMA_EMBED_MODEL`). `models.embed` uses `truncate=False`, so `CHUNK_MAX_CHARS` must stay within the model's context.
- Secret keys live only in backend environment variables. The browser sends a Supabase Bearer token, not cookies.
- API responses never include `owner_id`, `sha256`, or `storage_path`.
