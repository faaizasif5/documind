"""Agent tools against real Postgres + pgvector: user scoping, labels, search, page reads.

Skipped unless TEST_DATABASE_URL points at a disposable database (schema is recreated).
"""

import os
import re
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.db.base import Base
from app.models import Chunk, Document, DocumentStatus
from app.services.agent_tools import AgentToolbox
from app.services.providers.base import ToolCall

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL, reason="TEST_DATABASE_URL not set (needs Postgres + pgvector)"
)

OWNER = uuid.UUID("00000000-0000-4000-8000-000000000001")
OTHER = uuid.UUID("00000000-0000-4000-8000-000000000002")
DIM = get_settings().embedding_dim


def _vector(axis: int) -> list[float]:
    vector = [0.0] * DIM
    vector[axis] = 1.0
    return vector


class _Embedder:
    def __init__(self, axis: int = 0) -> None:
        self.axis = axis
        self.queries: list[str] = []

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [_vector(self.axis) for _ in texts]

    async def embed_query(self, text: str) -> list[float]:
        self.queries.append(text)
        return _vector(self.axis)


@pytest.fixture
async def factory() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    assert TEST_DATABASE_URL is not None
    engine = create_async_engine(TEST_DATABASE_URL, poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def _document(
    factory: async_sessionmaker[AsyncSession],
    user_id: uuid.UUID,
    filename: str,
    pages: dict[int, list[str]],
    *,
    axis: int = 0,
    age_minutes: int = 0,
) -> uuid.UUID:
    document_id = uuid.uuid4()
    async with factory() as session:
        session.add(
            Document(
                id=document_id,
                user_id=user_id,
                filename=filename,
                file_size=1,
                page_count=max(pages),
                status=DocumentStatus.ready,
                created_at=datetime.now(UTC) - timedelta(minutes=age_minutes),
            )
        )
        await session.flush()
        index = 0
        for page, contents in sorted(pages.items()):
            for content in contents:
                session.add(
                    Chunk(
                        document_id=document_id,
                        content=content,
                        page_number=page,
                        chunk_index=index,
                        embedding=_vector(axis),
                    )
                )
                index += 1
        await session.commit()
    return document_id


def _call(name: str, **arguments: object) -> ToolCall:
    return ToolCall(id="c", name=name, arguments=dict(arguments), raw_arguments="{}")


def _parts(content: str) -> tuple[str, str]:
    """The heading, and the document text inside its boundary."""
    header, opening, body, closing = content.split("\n")
    match = re.fullmatch(r'<document_text id="([0-9a-f]{8})">', opening)
    assert match is not None
    assert closing == f'</document_text id="{match[1]}">'
    return header, body


async def test_list_labels_only_the_users_documents_oldest_first(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _document(factory, OWNER, "new.pdf", {1: ["x"]}, age_minutes=1)
    await _document(factory, OWNER, "old.pdf", {1: ["x"], 2: ["y"]}, age_minutes=5)
    await _document(factory, OTHER, "secret.pdf", {1: ["x"]})

    result = await AgentToolbox(factory, _Embedder(), OWNER).run(_call("list_documents"))

    assert result.content == "D1: old.pdf (2 pages)\nD2: new.pdf (1 pages)"
    assert result.chunks == []


async def test_search_never_returns_another_users_chunks(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _document(factory, OWNER, "mine.pdf", {3: ["my passage"]})
    await _document(factory, OTHER, "secret.pdf", {1: ["their passage"] * 5})
    embedder = _Embedder()

    result = await AgentToolbox(factory, embedder, OWNER).run(
        _call("search_documents", query="  passage  ")
    )

    assert [chunk.filename for chunk in result.chunks] == ["mine.pdf"]
    assert _parts(result.content) == ("[D1 · mine.pdf · page 3]", "my passage")
    assert embedder.queries == ["passage"]


async def test_search_can_target_one_document_by_label(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _document(factory, OWNER, "a.pdf", {1: ["alpha"]}, age_minutes=2)
    await _document(factory, OWNER, "b.pdf", {1: ["beta"]}, age_minutes=1)
    toolbox = AgentToolbox(factory, _Embedder(), OWNER)

    result = await toolbox.run(_call("search_documents", query="q", document="d2"))
    missing = await toolbox.run(_call("search_documents", query="q", document="D9"))

    assert [chunk.content for chunk in result.chunks] == ["beta"]
    assert missing.content == "Error: document 'D9' not found."


async def test_read_page_returns_the_whole_page_in_order(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _document(factory, OWNER, "a.pdf", {1: ["intro"], 2: ["first half", "second half"]})
    toolbox = AgentToolbox(factory, _Embedder(), OWNER)

    result = await toolbox.run(_call("read_page", document="D1", page="2"))

    assert _parts(result.content) == ("[D1 · a.pdf · page 2]", "first half second half")
    assert [chunk.chunk_index for chunk in result.chunks] == [1, 2]


async def test_read_page_rejects_bad_pages_and_other_users_documents(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _document(factory, OWNER, "a.pdf", {1: ["x"], 2: ["y"]})
    await _document(factory, OTHER, "secret.pdf", {1: ["their text"]})
    toolbox = AgentToolbox(factory, _Embedder(), OWNER)

    out_of_range = await toolbox.run(_call("read_page", document="D1", page=3))
    not_a_page = await toolbox.run(_call("read_page", document="D1", page=True))
    other_users = await toolbox.run(_call("read_page", document="D2", page=1))

    assert out_of_range.content == "Error: D1 has pages 1 to 2."
    assert not_a_page.content == "Error: read_page got missing or invalid arguments: page."
    assert other_users.content == "Error: document 'D2' not found."
    assert other_users.chunks == []


async def test_chat_scoped_to_one_document_only_sees_that_document(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _document(factory, OWNER, "a.pdf", {1: ["alpha"]}, age_minutes=2)
    target = await _document(factory, OWNER, "b.pdf", {1: ["beta"]}, age_minutes=1)
    toolbox = AgentToolbox(factory, _Embedder(), OWNER, document_id=target)

    listed = await toolbox.run(_call("list_documents"))
    found = await toolbox.run(_call("search_documents", query="q"))

    assert listed.content == "D1: b.pdf (1 pages)"
    assert [chunk.content for chunk in found.chunks] == ["beta"]
