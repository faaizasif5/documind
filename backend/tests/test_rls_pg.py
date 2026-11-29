"""Row-level security, against the real migrations in a throwaway database.

Skipped unless TEST_DATABASE_URL points at a local Postgres with pgvector. Other tests build
tables from the models, which carry no RLS, so this one runs Alembic.
"""

import os
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy import make_url, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL, reason="TEST_DATABASE_URL not set (needs Postgres + pgvector)"
)

BACKEND = Path(__file__).resolve().parents[1]
USER = uuid.UUID("00000000-0000-4000-8000-000000000001")
TABLES = ("documents", "chunks", "ingestion_jobs")


class Database:
    """A fresh database, plus a role that has every table privilege (like Supabase's ``anon``)."""

    def __init__(self, url: str, engine: AsyncEngine, public_role: str) -> None:
        self._url = url
        self.engine = engine
        self.public_role = public_role

    def migrate(self, *command: str) -> None:
        # Both URLs are explicit: .env may point at the production database.
        env = os.environ | {"DATABASE_URL": self._url, "DATABASE_MIGRATION_URL": self._url}
        subprocess.run(
            [sys.executable, "-m", "alembic", *command],
            cwd=BACKEND,
            env=env,
            check=True,
            timeout=120,
            capture_output=True,
        )

    async def become_public(self, conn: AsyncConnection) -> None:
        await conn.execute(text(f"GRANT ALL ON ALL TABLES IN SCHEMA public TO {self.public_role}"))
        await conn.execute(text(f"SET LOCAL ROLE {self.public_role}"))


@pytest.fixture
async def database() -> AsyncIterator[Database]:
    assert TEST_DATABASE_URL is not None
    server = make_url(TEST_DATABASE_URL)
    assert server.host in {"localhost", "127.0.0.1"}
    suffix = uuid.uuid4().hex[:12]
    name, role = f"rls_{suffix}", f"rls_public_{suffix}"
    admin = create_async_engine(server, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    async with admin.connect() as conn:
        await conn.execute(text(f"CREATE DATABASE {name}"))
        await conn.execute(text(f"CREATE ROLE {role} NOLOGIN"))
    url = server.set(database=name).render_as_string(hide_password=False)
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        yield Database(url, engine, role)
    finally:
        await engine.dispose()
        async with admin.connect() as conn:
            await conn.execute(text(f"DROP DATABASE {name} WITH (FORCE)"))
            await conn.execute(text(f"DROP ROLE {role}"))
        await admin.dispose()


async def _seed(conn: AsyncConnection) -> None:
    document = uuid.uuid4()
    await conn.execute(
        text(
            "INSERT INTO documents (id, user_id, filename, file_size, page_count, status) "
            "VALUES (:id, :user, 'a.pdf', 1, 1, 'ready')"
        ),
        {"id": document, "user": USER},
    )
    await conn.execute(
        text(
            "INSERT INTO chunks (id, document_id, content, page_number, chunk_index, embedding) "
            "VALUES (:id, :document, 'secret', 1, 0, array_fill(0.1, ARRAY[1536])::vector)"
        ),
        {"id": uuid.uuid4(), "document": document},
    )
    await conn.execute(
        text(
            "INSERT INTO ingestion_jobs (id, document_id, pdf_bytes) VALUES (:id, :document, 'x')"
        ),
        {"id": uuid.uuid4(), "document": document},
    )


async def _counts(conn: AsyncConnection) -> list[int]:
    return [(await conn.execute(text(f"SELECT count(*) FROM {t}"))).scalar_one() for t in TABLES]


async def test_existing_rows_are_hidden_from_other_roles_but_not_from_the_app(
    database: Database,
) -> None:
    database.migrate("upgrade", "0004")
    async with database.engine.begin() as conn:
        await _seed(conn)

    database.migrate("upgrade", "head")

    async with database.engine.connect() as conn:
        assert await _counts(conn) == [1, 1, 1]
        await database.become_public(conn)
        assert await _counts(conn) == [0, 0, 0]
        with pytest.raises(DBAPIError, match="row-level security"):
            await conn.execute(
                text(
                    "INSERT INTO documents (id, user_id, filename, file_size, page_count, status) "
                    "VALUES (:id, :user, 'forged.pdf', 1, 1, 'ready')"
                ),
                {"id": uuid.uuid4(), "user": USER},
            )


async def test_every_public_table_has_row_level_security(database: Database) -> None:
    database.migrate("upgrade", "head")

    async with database.engine.connect() as conn:
        rows = await conn.execute(
            text(
                "SELECT relname FROM pg_class JOIN pg_namespace n ON n.oid = relnamespace "
                "WHERE nspname = 'public' AND relkind IN ('r', 'p') AND NOT relrowsecurity"
            )
        )
        assert rows.scalars().all() == []


async def test_the_lockdown_can_be_undone(database: Database) -> None:
    database.migrate("upgrade", "head")
    async with database.engine.begin() as conn:
        await _seed(conn)

    database.migrate("downgrade", "0004")

    async with database.engine.connect() as conn:
        await database.become_public(conn)
        assert await _counts(conn) == [1, 1, 1]
