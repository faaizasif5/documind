"""Search and page endpoints against real Postgres + pgvector, called with an API key.

Skipped unless TEST_DATABASE_URL points at a disposable database (schema is recreated).
"""

import os
import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.api.routes import search as search_route
from app.core.config import get_settings
from app.db.base import Base
from app.db.session import get_db_session, get_session_factory
from app.main import create_app
from app.models import Chunk, Document, DocumentStatus
from app.services.api_keys import create_api_key
from app.services.request_limits import UserRateLimiter

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL, reason="TEST_DATABASE_URL not set (needs Postgres + pgvector)"
)

OWNER = uuid.UUID("00000000-0000-4000-8000-000000000001")
OTHER = uuid.UUID("00000000-0000-4000-8000-000000000002")
DIM = get_settings().embedding_dim

Factory = async_sessionmaker[AsyncSession]


def _vector(axis: int) -> list[float]:
    vector = [0.0] * DIM
    vector[axis] = 1.0
    return vector


class _Embedder:
    def __init__(self) -> None:
        self.queries: list[str] = []
        self.fail = False

    async def embed_query(self, query: str) -> list[float]:
        if self.fail:
            raise RuntimeError("secret upstream detail")
        self.queries.append(query)
        return _vector(0)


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


@pytest.fixture
def embedder(monkeypatch: pytest.MonkeyPatch) -> _Embedder:
    fake = _Embedder()
    limiter = UserRateLimiter(3)
    monkeypatch.setattr(search_route, "get_embedding_provider", lambda _settings: fake)
    monkeypatch.setattr(search_route, "get_search_limiter", lambda _limit: limiter)
    return fake


@pytest.fixture
async def client(factory: Factory, embedder: _Embedder) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app()

    async def _db() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db_session] = _db
    app.dependency_overrides[get_session_factory] = lambda: factory
    async with factory() as session:
        _, key = await create_api_key(session, OWNER, "test")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test/api/v1",
        headers={"Authorization": f"Bearer {key}"},
    ) as http:
        yield http


async def _document(
    factory: Factory,
    user_id: uuid.UUID,
    filename: str,
    pages: dict[int, list[str]],
    *,
    axis: int = 0,
    page_count: int | None = None,
    status: DocumentStatus = DocumentStatus.ready,
) -> uuid.UUID:
    document_id = uuid.uuid4()
    contents = [(page, content) for page, items in sorted(pages.items()) for content in items]
    async with factory() as session:
        session.add(
            Document(
                id=document_id,
                user_id=user_id,
                filename=filename,
                file_size=1,
                page_count=page_count or max(pages),
                status=status,
            )
        )
        await session.flush()
        for index, (page, content) in enumerate(contents):
            session.add(
                Chunk(
                    document_id=document_id,
                    content=content,
                    page_number=page,
                    chunk_index=index,
                    embedding=_vector(axis),
                )
            )
        await session.commit()
    return document_id


async def test_search_returns_only_the_owners_passages_best_first(
    factory: Factory, client: httpx.AsyncClient, embedder: _Embedder
) -> None:
    far = await _document(factory, OWNER, "far.pdf", {2: ["far"]}, axis=1)
    near = await _document(factory, OWNER, "near.pdf", {3: ["near"]})
    await _document(factory, OTHER, "secret.pdf", {1: ["theirs"]})

    response = await client.post("/search", json={"query": "  what?  "})

    assert response.status_code == 200
    assert response.json()["results"] == [
        {
            "document_id": str(near),
            "filename": "near.pdf",
            "page_number": 3,
            "content": "near",
        },
        {"document_id": str(far), "filename": "far.pdf", "page_number": 2, "content": "far"},
    ]
    assert embedder.queries == ["what?"]


async def test_search_respects_document_and_limit(
    factory: Factory, client: httpx.AsyncClient
) -> None:
    await _document(factory, OWNER, "a.pdf", {1: ["a"]})
    target = await _document(factory, OWNER, "b.pdf", {1: ["b1", "b2", "b3"]})

    response = await client.post(
        "/search", json={"query": "q", "document_id": str(target), "limit": 2}
    )

    results = response.json()["results"]
    assert len(results) == 2
    assert {result["filename"] for result in results} == {"b.pdf"}


async def test_searching_another_users_document_is_404_and_costs_nothing(
    factory: Factory, client: httpx.AsyncClient, embedder: _Embedder
) -> None:
    theirs = await _document(factory, OTHER, "secret.pdf", {1: ["x"]})
    for document_id in (theirs, uuid.uuid4()):
        response = await client.post(
            "/search", json={"query": "q", "document_id": str(document_id)}
        )
        assert response.status_code == 404
    assert embedder.queries == []


async def test_search_over_the_limit_is_429_with_retry_after(
    client: httpx.AsyncClient, embedder: _Embedder
) -> None:
    for _ in range(3):
        assert (await client.post("/search", json={"query": "q"})).status_code == 200

    refused = await client.post("/search", json={"query": "q"})

    assert refused.status_code == 429
    assert refused.json()["error"]["code"] == "rate_limited"
    assert 1 <= int(refused.headers["Retry-After"]) <= 60
    assert len(embedder.queries) == 3


async def test_embedding_failure_is_502_without_leaking_details(
    client: httpx.AsyncClient, embedder: _Embedder
) -> None:
    embedder.fail = True
    response = await client.post("/search", json={"query": "q"})
    assert response.status_code == 502
    assert "secret" not in response.text


@pytest.mark.parametrize(
    "body",
    [
        {"query": "   "},
        {"query": "x" * 1001},
        {"query": "q", "limit": 0},
        {"query": "q", "limit": 11},
        {"query": "q", "document_id": "D1"},
    ],
)
async def test_invalid_search_is_rejected(
    client: httpx.AsyncClient, embedder: _Embedder, body: dict[str, object]
) -> None:
    assert (await client.post("/search", json=body)).status_code == 422
    assert embedder.queries == []


async def test_both_endpoints_require_credentials(client: httpx.AsyncClient) -> None:
    del client.headers["Authorization"]
    search = await client.post("/search", json={"query": "q"})
    page = await client.get(f"/documents/{uuid.uuid4()}/pages/1")
    assert (search.status_code, page.status_code) == (401, 401)
    assert search.headers["WWW-Authenticate"] == "Bearer"


async def test_read_page_joins_the_page_in_order(
    factory: Factory, client: httpx.AsyncClient
) -> None:
    overlap = "a sentence shared by both chunks."
    document_id = await _document(
        factory,
        OWNER,
        "a.pdf",
        {1: ["intro"], 2: [f"First. {overlap}", f"{overlap} Last."], 3: ["outro"]},
    )

    response = await client.get(f"/documents/{document_id}/pages/2")

    assert response.status_code == 200
    assert response.json() == {
        "document_id": str(document_id),
        "filename": "a.pdf",
        "page_number": 2,
        "page_count": 3,
        "text": f"First. {overlap} Last.",
    }


async def test_page_without_text_is_empty_not_missing(
    factory: Factory, client: httpx.AsyncClient
) -> None:
    document_id = await _document(factory, OWNER, "a.pdf", {1: ["x"]}, page_count=2)
    response = await client.get(f"/documents/{document_id}/pages/2")
    assert (response.status_code, response.json()["text"]) == (200, "")


async def test_read_page_rejects_bad_targets(factory: Factory, client: httpx.AsyncClient) -> None:
    mine = await _document(factory, OWNER, "a.pdf", {1: ["x"]})
    theirs = await _document(factory, OTHER, "secret.pdf", {1: ["x"]})
    busy = await _document(factory, OWNER, "busy.pdf", {1: ["x"]}, status=DocumentStatus.processing)

    async def status(document_id: uuid.UUID, page: int) -> int:
        return (await client.get(f"/documents/{document_id}/pages/{page}")).status_code

    assert await status(mine, 2) == 404
    assert await status(mine, 10**12) == 404
    assert await status(mine, 0) == 422
    assert await status(theirs, 1) == 404
    assert await status(uuid.uuid4(), 1) == 404
    assert await status(busy, 1) == 409
