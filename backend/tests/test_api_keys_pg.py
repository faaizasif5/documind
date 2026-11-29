"""API keys against real Postgres, through the HTTP routes.

Skipped unless TEST_DATABASE_URL points at a disposable database (schema is recreated).
"""

import asyncio
import os
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.auth import CurrentUser, get_current_user
from app.db.base import Base
from app.db.session import get_db_session
from app.main import create_app
from app.models import ApiKey, Document, DocumentStatus
from app.services.api_keys import (
    KEY_PREFIX,
    MAX_ACTIVE_KEYS,
    ApiKeyLimitError,
    create_api_key,
    generate_key,
    hash_key,
    resolve_api_key,
)

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL, reason="TEST_DATABASE_URL not set (needs Postgres + pgvector)"
)

OWNER = uuid.UUID("00000000-0000-4000-8000-000000000001")
OTHER = uuid.UUID("00000000-0000-4000-8000-000000000002")

Factory = async_sessionmaker[AsyncSession]


@pytest.fixture
async def factory() -> AsyncIterator[Factory]:
    assert TEST_DATABASE_URL is not None
    engine = create_async_engine(TEST_DATABASE_URL, poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


def _app(factory: Factory, signed_in_as: uuid.UUID | None = None) -> FastAPI:
    app = create_app()

    async def _db() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db_session] = _db
    if signed_in_as is not None:

        async def _user() -> CurrentUser:
            return CurrentUser(id=signed_in_as)

        app.dependency_overrides[get_current_user] = _user
    return app


def _client(
    factory: Factory, signed_in_as: uuid.UUID | None = None, key: str | None = None
) -> httpx.AsyncClient:
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app(factory, signed_in_as)),
        base_url="http://test/api/v1",
        headers=headers,
    )


async def _create(factory: Factory, user_id: uuid.UUID, name: str = "laptop") -> dict[str, Any]:
    async with _client(factory, user_id) as client:
        response = await client.post("/api-keys", json={"name": name})
    assert response.status_code == 201
    body: dict[str, Any] = response.json()
    return body


async def _add_document(factory: Factory, user_id: uuid.UUID, filename: str) -> uuid.UUID:
    document_id = uuid.uuid4()
    async with factory() as session:
        session.add(
            Document(
                id=document_id,
                user_id=user_id,
                filename=filename,
                file_size=1,
                page_count=1,
                status=DocumentStatus.ready,
            )
        )
        await session.commit()
    return document_id


def test_generated_keys_are_prefixed_and_unique() -> None:
    first, second = generate_key(), generate_key()
    assert first.startswith(KEY_PREFIX)
    assert first != second
    assert len(first) > 40


async def test_create_returns_key_once_and_stores_only_its_hash(factory: Factory) -> None:
    created = await _create(factory, OWNER, "  laptop  ")
    assert created["name"] == "laptop"
    assert created["key"].startswith(created["prefix"])

    async with _client(factory, OWNER) as client:
        listed = (await client.get("/api-keys")).json()
    assert [item["id"] for item in listed] == [created["id"]]
    assert "key" not in listed[0]
    assert "key_hash" not in listed[0]

    async with factory() as session:
        row = (await session.execute(select(ApiKey))).scalar_one()
    assert row.key_hash == hash_key(created["key"])
    assert created["key"] not in (row.prefix, row.name, row.key_hash)


async def test_key_lists_only_its_owners_documents(factory: Factory) -> None:
    await _add_document(factory, OWNER, "mine.pdf")
    await _add_document(factory, OTHER, "theirs.pdf")
    key = (await _create(factory, OWNER))["key"]

    async with _client(factory, key=key) as client:
        response = await client.get("/documents")
    assert response.status_code == 200
    assert [item["filename"] for item in response.json()] == ["mine.pdf"]


async def test_key_is_rejected_everywhere_except_reads(factory: Factory) -> None:
    document_id = await _add_document(factory, OWNER, "mine.pdf")
    created = await _create(factory, OWNER)

    async with _client(factory, key=created["key"]) as client:
        responses = [
            await client.post("/api-keys", json={"name": "more"}),
            await client.get("/api-keys"),
            await client.delete(f"/api-keys/{created['id']}"),
            await client.post("/documents", files={"file": ("a.pdf", b"x", "application/pdf")}),
            await client.delete(f"/documents/{document_id}"),
            await client.post("/chat", json={"question": "hi"}),
        ]
    assert [response.status_code for response in responses] == [401] * len(responses)


@pytest.mark.parametrize("key", [KEY_PREFIX, f"{KEY_PREFIX}unknown", "not-a-key"])
async def test_unknown_key_is_unauthorized(factory: Factory, key: str) -> None:
    async with _client(factory, key=key) as client:
        response = await client.get("/documents")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


async def test_revoked_key_stops_working_and_leaves_the_list(factory: Factory) -> None:
    created = await _create(factory, OWNER)
    async with _client(factory, OWNER) as client:
        assert (await client.delete(f"/api-keys/{created['id']}")).status_code == 204
        assert (await client.get("/api-keys")).json() == []
        assert (await client.delete(f"/api-keys/{created['id']}")).status_code == 404

    async with _client(factory, key=created["key"]) as client:
        assert (await client.get("/documents")).status_code == 401


async def test_another_users_key_looks_missing(factory: Factory) -> None:
    created = await _create(factory, OWNER)
    async with _client(factory, OTHER) as client:
        assert (await client.get("/api-keys")).json() == []
        assert (await client.delete(f"/api-keys/{created['id']}")).status_code == 404

    async with _client(factory, key=created["key"]) as client:
        assert (await client.get("/documents")).status_code == 200


async def test_active_key_limit_frees_up_after_revoking(factory: Factory) -> None:
    created = [await _create(factory, OWNER, f"key {n}") for n in range(MAX_ACTIVE_KEYS)]
    async with _client(factory, OWNER) as client:
        refused = await client.post("/api-keys", json={"name": "one too many"})
        assert refused.status_code == 409
        assert refused.json()["error"]["code"] == "conflict"
        await client.delete(f"/api-keys/{created[0]['id']}")
        assert (await client.post("/api-keys", json={"name": "ok now"})).status_code == 201
    await _create(factory, OTHER)


async def test_parallel_creation_cannot_exceed_the_limit(factory: Factory) -> None:
    async def create() -> bool:
        async with factory() as session:
            try:
                await create_api_key(session, OWNER, "parallel")
            except ApiKeyLimitError:
                return False
            return True

    results = await asyncio.gather(*(create() for _ in range(MAX_ACTIVE_KEYS + 3)))
    assert results.count(True) == MAX_ACTIVE_KEYS


@pytest.mark.parametrize("name", ["", "   ", "x" * 81])
async def test_invalid_name_is_rejected(factory: Factory, name: str) -> None:
    async with _client(factory, OWNER) as client:
        response = await client.post("/api-keys", json={"name": name})
    assert response.status_code == 422


async def test_last_used_is_recorded_at_most_once_a_minute(factory: Factory) -> None:
    key = (await _create(factory, OWNER))["key"]

    async def use() -> datetime | None:
        async with factory() as session:
            assert await resolve_api_key(session, key) == OWNER
        async with factory() as session:
            return (await session.execute(select(ApiKey.last_used_at))).scalar_one()

    first = await use()
    assert first is not None
    assert await use() == first

    earlier = datetime.now(UTC) - timedelta(minutes=5)
    async with factory() as session:
        await session.execute(update(ApiKey).values(last_used_at=earlier))
        await session.commit()
    latest = await use()
    assert latest is not None and latest > earlier


async def test_resolving_a_key_leaves_no_open_transaction(factory: Factory) -> None:
    key = (await _create(factory, OWNER))["key"]
    async with factory() as session:
        for _ in range(2):
            await resolve_api_key(session, key)
            assert not session.in_transaction()
