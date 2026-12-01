"""CachedAgent replays cached evidence from a real Postgres (skipped without TEST_DATABASE_URL)."""

import json
import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.db.base import Base
from app.models import Chunk, Document, DocumentStatus
from evals.agent_runs import CachedAgent, agent_cache_key
from evals.embedding_cache import CacheMissError
from evals.generation import TextCache

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL, reason="TEST_DATABASE_URL not set (needs Postgres + pgvector)"
)

USER = uuid.UUID("00000000-0000-4000-8000-0000000000e1")
DOC = uuid.UUID("00000000-0000-4000-8000-0000000000d1")
STATS = {
    "rounds": 2,
    "tool_calls": 2,
    "prompt_tokens": 900,
    "completion_tokens": 40,
    "stop_reason": "done",
    "model_seconds": 1.1,
    "steps": ["Searching: x", "Reading D1 page 2"],
}


@pytest.fixture
async def factory() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    assert TEST_DATABASE_URL is not None
    engine = create_async_engine(TEST_DATABASE_URL, poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions() as session:
        session.add(
            Document(
                id=DOC,
                user_id=USER,
                filename="a.pdf",
                file_size=1,
                page_count=3,
                status=DocumentStatus.ready,
            )
        )
        await session.flush()
        for index in range(3):
            session.add(
                Chunk(
                    document_id=DOC,
                    content=f"chunk {index}",
                    page_number=index + 1,
                    chunk_index=index,
                    embedding=[0.0] * get_settings().embedding_dim,
                )
            )
        await session.commit()
    yield sessions
    await engine.dispose()


def _agent(
    factory: async_sessionmaker[AsyncSession], cache: TextCache, evidence: list[list[object]]
) -> CachedAgent:
    settings = get_settings()
    cache.put(
        agent_cache_key("groq:m", settings, "Q?", ""),
        json.dumps({"evidence": evidence, "stats": STATS}),
    )
    return CachedAgent(
        None,
        cache,
        factory,
        None,  # type: ignore[arg-type]
        settings,
        model="groq:m",
        user_id=USER,
    )


async def test_replay_rebuilds_chunks_in_cached_order(
    factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    agent = _agent(factory, TextCache(tmp_path / "a.jsonl"), [[str(DOC), 2], [str(DOC), 0]])

    run = await agent("Q?", [])

    assert [(c.chunk_index, c.page_number, c.content) for c in run.evidence] == [
        (2, 3, "chunk 2"),
        (0, 1, "chunk 0"),
    ]
    assert run.stats.steps == STATS["steps"]
    assert agent.hits == 1


async def test_replay_fails_loudly_when_cached_chunks_are_gone(
    factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    agent = _agent(factory, TextCache(tmp_path / "a.jsonl"), [[str(DOC), 0], [str(DOC), 7]])

    with pytest.raises(CacheMissError):
        await agent("Q?", [])
