"""Throwaway Postgres databases built by the real migrations.

Building tables from the models is quicker, but the models carry no RLS, grants or policies.
"""

import asyncio
import os
import subprocess
import sys
import uuid
from pathlib import Path

from sqlalchemy import URL, make_url, text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

_BACKEND = Path(__file__).resolve().parents[1]


def unique_name(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


async def run_admin(server: URL, *statements: str) -> None:
    """Run ``statements`` outside a transaction, on a local server only."""
    assert server.host in {"localhost", "127.0.0.1"}
    engine = create_async_engine(server, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    async with engine.connect() as conn:
        for statement in statements:
            await conn.execute(text(statement))
    await engine.dispose()


def alembic(url: str, *command: str) -> None:
    # Both URLs are explicit: .env may point at the production database.
    env = os.environ | {"DATABASE_URL": url, "DATABASE_MIGRATION_URL": url}
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *command],
        cwd=_BACKEND,
        env=env,
        timeout=120,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def url_for(server: URL, name: str) -> str:
    return server.set(database=name).render_as_string(hide_password=False)


def build_template(test_database_url: str) -> str:
    """A database at the latest migration, to copy for each test."""
    server = make_url(test_database_url)
    name = unique_name("documind_template")
    asyncio.run(run_admin(server, f"CREATE DATABASE {name}"))
    alembic(url_for(server, name), "upgrade", "head")
    return name
