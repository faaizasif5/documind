"""The per-user document cap, against the real migrations (RLS and role included).

Skipped unless TEST_DATABASE_URL points at a local Postgres with pgvector.
"""

import asyncio
import os
import uuid
from collections.abc import AsyncIterator

import fitz
import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.auth import CurrentUser, get_current_user
from app.core.config import get_settings
from app.db.session import get_session_factory
from app.main import create_app
from app.models import Document

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"),
    reason="TEST_DATABASE_URL not set (needs Postgres + pgvector)",
)

Factory = async_sessionmaker[AsyncSession]
CAP = 2


@pytest.fixture
async def factory(migrated_url: str) -> AsyncIterator[Factory]:
    engine = create_async_engine(migrated_url, poolclass=NullPool)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


def _client(factory: Factory, user_id: uuid.UUID) -> httpx.AsyncClient:
    app = create_app()
    settings = get_settings().model_copy(update={"max_documents_per_user": CAP})
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_session_factory] = lambda: factory
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(id=user_id)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test/api/v1")


def _pdf() -> bytes:
    pdf = fitz.open()
    pdf.new_page().insert_text((72, 72), "hello")
    data: bytes = pdf.tobytes()
    pdf.close()
    return data


async def _upload(client: httpx.AsyncClient) -> httpx.Response:
    return await client.post("/documents", files={"file": ("a.pdf", _pdf(), "application/pdf")})


async def test_the_cap_is_per_user_and_deleting_makes_room(factory: Factory) -> None:
    user, other = uuid.uuid4(), uuid.uuid4()
    async with _client(factory, user) as client, _client(factory, other) as other_client:
        first = await _upload(client)
        assert first.status_code == 202
        assert (await _upload(client)).status_code == 202

        refused = await _upload(client)
        assert refused.status_code == 409
        assert refused.json()["error"]["code"] == "conflict"
        assert "up to 2 documents" in refused.json()["error"]["message"]
        assert (await _upload(other_client)).status_code == 202

        deleted = await client.delete(f"/documents/{first.json()['id']}")
        assert deleted.status_code == 204
        assert (await _upload(client)).status_code == 202


async def test_simultaneous_uploads_cannot_pass_the_cap(factory: Factory) -> None:
    user = uuid.uuid4()
    async with _client(factory, user) as client:
        responses = await asyncio.gather(*(_upload(client) for _ in range(8)))

    assert sorted(response.status_code for response in responses) == [202] * CAP + [409] * 6
    async with factory() as session:
        query = select(func.count()).select_from(Document).where(Document.user_id == user)
        assert await session.scalar(query) == CAP
