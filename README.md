# AGI-4 Knowledge Graph RAG Engine

Upload research PDFs, organize them into groups, and ask questions that the engine answers with paper and page citations. The app lets you explore links between papers and compare standard RAG with GraphRAG.

See the [project website](https://kgrag.netlify.app/) for the team, project documents, and more details.

## Components and tools

| Component or tool | Role |
| --- | --- |
| React frontend | Uploads PDFs, manages groups, displays the paper graph, and compares answers. |
| FastAPI backend | Indexes PDFs, retrieves evidence, and returns cited answers. |
| Supabase | Handles Google sign-in, stores source PDFs, and keeps document and group records. |
| Neo4j | Stores links between similar papers. |
| Qdrant | Stores and searches passage embeddings. |
| Ollama | Runs the chat and embedding models locally. |
| Docker Compose | Starts the local application and its services. |
| Project website (Netlify) | Publishes the project overview and documents. |

## Local setup

1. Install Docker with the Compose plugin. In your Supabase project, run [`supabase/schema.sql`](supabase/schema.sql) in the SQL Editor and create a private Storage bucket.
2. Enable Google under **Authentication → Sign In / Providers**. Add the Google OAuth client ID and secret, register the callback URL shown by Supabase in Google Cloud, and add `http://localhost:3000` to the Supabase redirect allowlist. In **Authentication → JWT Signing Keys**, make an ES256 or RS256 key active; the backend rejects HS256 tokens.
3. Create `.env` in the repository root:

   ```dotenv
   NEO4J_PASSWORD=<choose at least 8 characters>
   SUPABASE_URL=https://<project-ref>.supabase.co
   SUPABASE_SECRET_KEY=<Supabase secret key>
   SUPABASE_JWKS_URL=https://<project-ref>.supabase.co/auth/v1/.well-known/jwks.json
   SUPABASE_STORAGE_BUCKET=<private bucket name>
   OLLAMA_LLM_MODEL=gemma4:12b
   OLLAMA_EMBED_MODEL=qwen3-embedding:0.6b
   VITE_SUPABASE_URL=https://<project-ref>.supabase.co
   VITE_SUPABASE_PUBLISHABLE_KEY=<Supabase publishable key>
   ```

4. Start the stack from the repository root. The first start downloads both Ollama models before the backend starts.

   ```bash
   docker compose up --build -d
   ```

5. Open [localhost:3000](http://localhost:3000) and sign in with Google. To stop the stack, run `docker compose down`.

For NVIDIA GPU support, if Docker can access the GPU, add `-f docker-compose.yaml -f docker-compose.gpu.yaml` to the Compose command before `up`.

## Repository layout

| Path | Contents |
| --- | --- |
| [`backend/`](backend/) | FastAPI app and maintenance scripts |
| [`frontend/`](frontend/) | React app and graph visualization |
| [`supabase/`](supabase/) | Postgres schema and access policies |
| [`corpus/`](corpus/) | Sample research PDFs |
| [`site/`](site/) | Static project website and documents |
| [`docker-compose.yaml`](docker-compose.yaml), [`docker-compose.gpu.yaml`](docker-compose.gpu.yaml) | Local stack and optional NVIDIA GPU configuration |
| [`netlify.toml`](netlify.toml) | Project website deployment settings |
