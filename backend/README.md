# DocuMind backend

FastAPI service: uploads and ingestion, search, streamed chat with citations, research mode and API keys.

## Local setup

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
Copy-Item .env.example .env      # then fill in the values
alembic upgrade head
fastapi dev app/main.py          # http://127.0.0.1:8000/docs
```

Settings are in [`.env.example`](.env.example) and `app/core/config.py`. Unknown keys in `.env` stop the app
from starting.

## Endpoints (`/api/v1`)

| Endpoint | Purpose | API key |
|---|---|---|
| `GET /healthz` | Health check, public | - |
| `POST /documents` | Upload a PDF (202, processed in the background) | No |
| `GET /documents` | List | Yes |
| `GET /documents/{id}` | One document | No |
| `DELETE /documents/{id}` | Delete | No |
| `GET /documents/{id}/pages/{n}` | Text of one page | Yes |
| `POST /search` | Passages by meaning | Yes |
| `POST /chat` | Streamed answer (Server-Sent Events) | No |
| `GET`, `POST /api-keys`, `DELETE /api-keys/{id}` | Personal read-only keys | No |

Everything except the health check needs a Supabase access token; "Yes" also accepts a personal API key.

## Ingestion

`POST /documents` saves the document and an `ingestion_jobs` row in one transaction. A worker in the same
process claims jobs, embeds in batches, commits progress and resumes after a restart. A provider's daily
quota reschedules the job instead of failing it.

## Database migrations

Alembic uses the Supabase **session pooler** (`DATABASE_MIGRATION_URL`, port 5432). The app uses the
**transaction pooler** (`DATABASE_URL`, port 6543).

```powershell
alembic upgrade head
alembic downgrade -1
alembic revision --autogenerate -m "describe change"
```

Apply migrations **before** deploying code that needs them. Migration 0006 creates the `documind_app` role,
so the migrating user needs `CREATEROLE`.

## Checks

```powershell
ruff check . ; ruff format --check . ; mypy . ; pytest -q
```

Tests never call an AI API. Tests named `*_pg.py` need a local, disposable Postgres with pgvector and are
skipped without it:

```powershell
docker run -d --name documind-pg -p 5433:5432 -e POSTGRES_PASSWORD=postgres pgvector/pgvector:pg16
docker exec documind-pg psql -U postgres -c "CREATE DATABASE documind_test"
$env:TEST_DATABASE_URL = "postgresql+asyncpg://postgres:postgres@localhost:5433/documind_test"
```

Evaluations: [`evals/README.md`](evals/README.md).

## Deployment

Render builds with Poetry (`poetry install --no-root`) and runs one `uvicorn` worker. There is no lock file,
so a build takes the newest allowed packages. `requires-python` must stay below 4.0, or Poetry rejects
`langfuse`.
