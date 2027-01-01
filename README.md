# AI Due Diligence Copilot

AI Due Diligence Copilot is a full-stack application for researching companies and analyzing uploaded financial documents. It combines a Next.js dashboard, a FastAPI API, PostgreSQL, Qdrant vector search, and RAG-based AI analysis.

## Highlights

- Register and authenticate users with JWT bearer tokens
- Create and manage company profiles
- Upload PDF, DOCX, and other supported documents
- Extract financial metrics and calculate ratios, trends, CAGR, and financial health
- Generate risk, opportunity, and executive-summary analysis
- Compare companies side by side
- Chat with uploaded documents using hybrid BM25 and vector retrieval
- Cite source documents in analysis responses
- Generate and download PDF reports
- Persist uploaded files and analysis data across restarts

## Stack

| Layer | Technology |
| --- | --- |
| Frontend | Next.js 14, React 18, TypeScript, Tailwind CSS, Radix UI, Recharts |
| Backend | Python 3.12, FastAPI, SQLAlchemy 2, Pydantic, Uvicorn |
| Database | PostgreSQL 16 |
| Vector store | Qdrant |
| Embeddings | Local FastEmbed/ONNX `all-MiniLM-L6-v2` model (384 dimensions) or OpenAI-compatible embeddings |
| LLM | Google Gemini or OpenAI-compatible API |
| Documents | PyMuPDF, python-docx |
| Reports | fpdf2 |
| End-to-end tests | Cypress |

## Application Architecture

```text
Browser
  |
  | http://localhost:3407
  v
Next.js frontend
  |
  | http://localhost:8000
  v
FastAPI backend
  |                         |
  | PostgreSQL              | Qdrant
  v                         v
localhost:55432        localhost:16333
```

Docker Compose provides the application and its infrastructure. PostgreSQL, Qdrant, uploaded files, and downloaded ONNX models are persisted in Docker volumes or bind mounts.

## Prerequisites

Choose one of the following setup methods.

### Docker setup

- Docker Desktop
- Docker Compose
- A Gemini API key, or an OpenAI-compatible API key

### Local setup

- Python 3.12 or newer
- Node.js 20 or newer
- PostgreSQL 16 or newer
- A running Qdrant instance
- A Gemini API key or OpenAI-compatible API key

## Configuration

Copy the example environment file:

```powershell
Copy-Item .env.example .env
```

PowerShell 7, Command Prompt, and Bash users can also use:

```bash
cp .env.example .env
```

Then set at least `GEMINI_API_KEY` or `LLM_API_KEY`, and replace `JWT_SECRET` with a random value of at least 32 characters.

### Database and Qdrant

```env
POSTGRES_USER=postgres
POSTGRES_PASSWORD=postgres
POSTGRES_DB=due_diligence
DATABASE_URL=postgresql+asyncpg://postgres:postgres@postgres:5432/due_diligence

QDRANT_URL=http://qdrant:6333
QDRANT_COLLECTION=documents
```

Inside Docker, keep the `postgres` and `qdrant` hostnames above.

For local services behind the Compose host ports, use:

```env
DATABASE_URL=postgresql+asyncpg://postgres:postgres@localhost:55432/due_diligence
QDRANT_URL=http://localhost:16333
```

### LLM provider

Gemini:

```env
LLM_PROVIDER=gemini
GEMINI_API_KEY=your-gemini-api-key
GEMINI_MODEL=gemini-2.5-flash
GEMINI_FALLBACK_MODELS=gemini-3.8-flash,gemini-3.5-flash-lite
GEMINI_MAX_RETRIES_PER_MODEL=1
GEMINI_RETRY_BASE_SECONDS=1
GEMINI_RETRY_MAX_SECONDS=8
```

`GEMINI_FALLBACK_MODELS` is a comma-separated ordered list; use model IDs currently enabled for your Gemini API key. A transient 503 is retried at most once per model with exponential backoff and jitter. A daily quota 429 is not retried on that model; the provider tries the next configured model. Retry-After/reset hints are observed for transient errors and returned to API clients when a final failure includes a reset delay. Keep retries low on free-tier deployments to avoid additional quota use.

OpenAI or an OpenAI-compatible provider:

```env
LLM_PROVIDER=openai
LLM_API_KEY=your-api-key
LLM_BASE_URL=https://api.openai.com/v1
LLM_MODEL=gpt-4o-mini
```

### Embeddings

Local embeddings are the default and do not require an API key:

```env
EMBEDDING_PROVIDER=local
EMBEDDING_MODEL=all-MiniLM-L6-v2
```

To use OpenAI embeddings:

```env
EMBEDDING_PROVIDER=openai
LLM_API_KEY=your-openai-api-key
EMBEDDING_MODEL=text-embedding-3-small
EMBEDDING_DIMENSIONS=1536
```

Changing the embedding provider or dimensions requires a new Qdrant collection and document reprocessing. The existing collection is never deleted automatically.

### Authentication and application

```env
JWT_SECRET=replace-with-at-least-32-random-characters
JWT_ALGORITHM=HS256
JWT_EXPIRATION_MINUTES=1440

CORS_ORIGINS=http://localhost:3000,http://localhost:3407
UPLOAD_DIR=data/uploads
MAX_FILE_SIZE_MB=10
```

`CORS_ORIGINS` is a comma-separated allowlist; wildcard origins are rejected. Never expose JWT secrets, API keys, or Supabase service-role credentials in source control.

## Run with Docker Compose

Create `.env`, then start all services from the project root:

```bash
docker compose up --build
```

Open the application:

- **Application:** http://localhost:3407
- **Backend:** http://localhost:8000
- **API documentation:** http://localhost:8000/docs
- **Health check:** http://localhost:8000/api/health
- **PostgreSQL:** localhost:55432
- **Qdrant HTTP:** localhost:16333
- **Qdrant gRPC:** localhost:16334

Stop the application:

```bash
docker compose down
```

Stop the application and delete its PostgreSQL and Qdrant volumes:

```bash
docker compose down -v
```

## Run locally

### 1. Start PostgreSQL and Qdrant

Start the infrastructure with Docker even if you run the application code locally:

```bash
docker compose up -d postgres qdrant
```

Use the local database and Qdrant URLs shown in the Configuration section.

### 2. Start the backend

```powershell
cd backend
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

macOS or Linux:

```bash
cd backend
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Run backend commands from the `backend` directory so Pydantic settings and Python imports resolve the application correctly.

### 3. Start the frontend

```bash
cd frontend
npm install
npm run dev
```

Open http://localhost:3000. Set `NEXT_PUBLIC_API_URL=http://localhost:8000` in `frontend/.env.local` for local frontend development.

## API Overview

All application routes are under `/api`.

| Route group | Purpose |
| --- | --- |
| `/api/auth` | Register, log in, read the current user, and log out |
| `/api/companies` | Create, list, retrieve, delete, and analyze companies |
| `/api/documents` | Upload, list, retrieve, and delete documents |
| `/api/chat` | Create sessions and ask document-aware questions |
| `/api/analysis` | Financial health, risks, opportunities, summaries, and comparisons |
| `/api/reports` | Generate, retrieve, and download reports |
| `/api/health` | Check backend availability |
| `/health` | Render health check (also verifies database connectivity) |

Most company, document, chat, analysis, and report operations require an authenticated JWT.

## Testing

### Backend

Run the Python tests from the `backend` directory:

```bash
python -m pytest -v
```

The suite covers financial calculations, RAG retrieval and reranking, report generation, and related backend behavior.

### Frontend

Run lint and production build checks from the `frontend` directory:

```bash
npm run lint
npm run build
```

### Cypress

Install dependencies at the repository root:

```bash
npm install
```

Start the application locally or with Docker, then run all end-to-end specs:

```bash
npm run cy:run
```

Open the Cypress runner:

```bash
npm run cy:open
```

For Compose, set `CYPRESS_BASE_URL=http://localhost:3407` when running Cypress from the host.

## Production deployment

For Render, set the Gemini API key and verify the configured primary and fallback model IDs are available to that key. The `render.yaml` blueprint includes bounded retry defaults; `GEMINI_MODEL`, `GEMINI_FALLBACK_MODELS`, and the three `GEMINI_*RETRY*` settings can be overridden in the Render dashboard. The implementation uses the existing Gemini SDK and a shared client, so it adds no paid service or dependency and keeps request retries bounded for Render's free instance.

Production uses FastEmbed's CPU/ONNX runtime rather than PyTorch, bounded embedding batches, small PostgreSQL connection pools, private Supabase document storage, explicit HTTPS CORS origins, and upload/authentication rate limits. A Qdrant dimension mismatch fails safely without deleting vectors; use a new collection and reprocess documents to migrate embeddings.

## Project Structure

```text
backend/
  app/
    analysis/       Financial health, risk, opportunity, and summary logic
    api/            FastAPI route handlers
    database/       SQLAlchemy models, schemas, and database setup
    financial/      Extraction, ratios, and trend analysis
    rag/            Parsing, chunking, retrieval, reranking, and generation
    services/       Company, document, report, embedding, and LLM services
  tests/            Backend pytest suites
frontend/
  src/
    app/            Next.js pages and layouts
    components/     Dashboard, chat, company, document, financial, and UI components
    contexts/       Authentication and application context
    lib/            Frontend utilities
    types/          Shared TypeScript types
cypress/
  e2e/              Authentication, dashboard, and feature test suites
  fixtures/         Test data
data/
  uploads/          Persisted uploaded documents
```

## Troubleshooting

### The frontend cannot reach the backend

- For Docker, open http://localhost:3407 and confirm the backend is reachable at http://localhost:8000/api/health.
- For local development, set `NEXT_PUBLIC_API_URL=http://localhost:8000` in `frontend/.env.local`.
- Restart the frontend after changing `NEXT_PUBLIC_API_URL`; Next.js inlines this value at build time.

### PostgreSQL or Qdrant fails to start

Run `docker compose ps` and inspect logs:

```bash
docker compose logs postgres qdrant backend
```

If a host port conflicts with another process, stop the conflicting service or update the host ports in `docker-compose.yml`.

### LLM requests fail

- Confirm `LLM_PROVIDER` matches the configured credentials.
- Confirm `GEMINI_API_KEY` or `LLM_API_KEY` is set.
- For Gemini, verify the key and model are available for the configured account.
- For an OpenAI-compatible endpoint, verify `LLM_BASE_URL` is reachable.

### Qdrant or first document upload is slow

The first local embedding request may download the configured Hugging Face model. Docker pre-downloads `all-MiniLM-L6-v2` during the backend image build and caches it in the `hf_cache` volume.
