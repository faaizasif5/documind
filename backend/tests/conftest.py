import asyncio
import os
from collections.abc import AsyncIterator, Iterator

import pytest
from sqlalchemy import make_url

from app.services.request_limits import (
    get_chat_limiters,
    get_search_limiter,
    get_upload_limiter,
)
from tests.pg import build_template, run_admin, unique_name, url_for

# Provide required settings for the whole test session before any app import
# triggers Settings() construction.
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://u:p@localhost:5432/db")
os.environ.setdefault("SUPABASE_URL", "https://example.supabase.co")
os.environ.setdefault("SUPABASE_JWT_SECRET", "test-supabase-jwt-secret")
os.environ.setdefault("GEMINI_API_KEY", "test-gemini-key")
os.environ.setdefault("GROQ_API_KEY", "test-groq-key")
os.environ.setdefault("INGESTION_WORKER_ENABLED", "false")
# Overrides a developer's .env, so tests never send traces.
os.environ["LANGFUSE_PUBLIC_KEY"] = ""
os.environ["LANGFUSE_SECRET_KEY"] = ""


@pytest.fixture(autouse=True)
def _fresh_limits() -> None:
    """Request counts are process-wide, so one test's requests would count in the next."""
    for getter in (get_search_limiter, get_chat_limiters, get_upload_limiter):
        getter.cache_clear()


@pytest.fixture(scope="session")
def _template() -> Iterator[str]:
    test_database_url = os.environ["TEST_DATABASE_URL"]
    name = build_template(test_database_url)
    yield name
    asyncio.run(run_admin(make_url(test_database_url), f"DROP DATABASE {name} WITH (FORCE)"))


@pytest.fixture
async def migrated_url(_template: str) -> AsyncIterator[str]:
    """A database of its own for each test, at the latest migration."""
    server = make_url(os.environ["TEST_DATABASE_URL"])
    name = unique_name("documind_copy")
    await run_admin(server, f"CREATE DATABASE {name} TEMPLATE {_template}")
    yield url_for(server, name)
    await run_admin(server, f"DROP DATABASE {name} WITH (FORCE)")
