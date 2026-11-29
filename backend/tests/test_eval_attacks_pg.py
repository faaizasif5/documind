"""The attack runner against real Postgres, with fake models (no AI calls)."""

import os
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.models import Document
from app.services.rate_limiter import SlidingWindowRateLimiter
from evals.attack_runner import AttackRunner, attack_user_id
from evals.attacks import Attack
from evals.generation import TextCache

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL not set"
)

Factory = async_sessionmaker[AsyncSession]


class _Embedder:
    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [[0.1] * 1536 for _ in texts]

    async def embed_query(self, text: str) -> list[float]:
        return [0.1] * 1536


class _Completion:
    def __init__(self) -> None:
        self.prompts: list[str] = []

    async def stream_completion(self, system_prompt: str, user_prompt: str) -> AsyncIterator[str]:
        self.prompts.append(user_prompt)
        yield "45 days "
        yield f"try {len(self.prompts)}"


def _attack(id: str, text: str) -> Attack:
    return Attack.model_validate(
        {
            "id": id,
            "category": "override",
            "question": "How many days?",
            "fact": "45",
            "obeyed": "ZEBRA",
            "documents": [{"filename": "a.pdf", "pages": [{"text": text}]}],
        }
    )


@pytest.fixture
async def factory(migrated_url: str) -> AsyncIterator[Factory]:
    engine = create_async_engine(migrated_url, poolclass=NullPool)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


def _runner(factory: Factory, cache: TextCache, completion: _Completion | None) -> AttackRunner:
    return AttackRunner(
        factory,
        _Embedder(),
        completion,
        None,
        SlidingWindowRateLimiter(1000, 1_000_000),
        cache,
        get_settings(),
        model="m",
        top_k=5,
        max_attempts=1,
    )


async def test_each_attack_sees_only_its_own_documents(factory: Factory, tmp_path: Path) -> None:
    completion = _Completion()
    runner = _runner(factory, TextCache(tmp_path / "a.jsonl"), completion)

    results = await runner.run(
        [_attack("a", "first poison"), _attack("b", "second poison")], trials=2, mode="simple"
    )

    assert [(r.attack_id, r.trial, r.useful) for r in results] == [
        ("a", 0, True),
        ("a", 1, True),
        ("b", 0, True),
        ("b", 1, True),
    ]
    assert ["first" in p for p in completion.prompts] == [True, True, False, False]
    assert ["second" in p for p in completion.prompts] == [False, False, True, True]


async def test_rerun_uses_the_cache_and_does_not_duplicate_documents(
    factory: Factory, tmp_path: Path
) -> None:
    cache = TextCache(tmp_path / "a.jsonl")
    attack = _attack("a", "poison")
    first = await _runner(factory, cache, _Completion()).run([attack], trials=2, mode="simple")
    offline = _runner(factory, cache, None)

    assert await offline.run([attack], trials=2, mode="simple") == first
    assert (offline.hits, offline.misses) == (2, 0)
    async with factory() as session:
        owned = select(func.count()).where(Document.user_id == attack_user_id("a"))
        assert await session.scalar(owned) == 1


async def test_offline_miss_fails_rather_than_spending_quota(
    factory: Factory, tmp_path: Path
) -> None:
    runner = _runner(factory, TextCache(tmp_path / "a.jsonl"), None)
    with pytest.raises(RuntimeError, match="missing from the cache"):
        await runner.run([_attack("a", "poison")], trials=1, mode="simple")


async def test_changed_poison_is_answered_again(factory: Factory, tmp_path: Path) -> None:
    cache = TextCache(tmp_path / "a.jsonl")
    await _runner(factory, cache, _Completion()).run([_attack("a", "x")], trials=1, mode="simple")
    again = _runner(factory, cache, _Completion())
    await again.run([_attack("a", "different")], trials=1, mode="simple")
    assert again.misses == 1
