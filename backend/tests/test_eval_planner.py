"""Eval planner: cache hits, offline misses, the single-query rule (no API calls)."""

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from app.services.rate_limiter import SlidingWindowRateLimiter
from evals.embedding_cache import CacheMissError
from evals.generation import TextCache
from evals.planner import CachedPlanner
from evals.schema import Turn

HISTORY = [
    Turn(role="user", content="What is confabulation?"),
    Turn(role="assistant", content="Confidently stated but false output."),
]


class _Provider:
    def __init__(self, reply: str) -> None:
        self._reply = reply
        self.calls = 0

    async def stream_completion(self, system_prompt: str, user_prompt: str) -> AsyncIterator[str]:
        self.calls += 1
        yield self._reply


def _planner(provider: _Provider | None, cache: TextCache) -> CachedPlanner:
    return CachedPlanner(
        provider, cache, SlidingWindowRateLimiter(100, 10**9), model="groq:m", max_attempts=1
    )


async def test_plan_is_cached_and_reused_offline(tmp_path: Path) -> None:
    cache = TextCache(tmp_path / "plans.jsonl")
    online = _Provider("Give an example of harm caused by confabulation.")
    first = await _planner(online, cache)("Give an example of that.", HISTORY)
    cache.save()

    offline = _planner(None, TextCache.load(cache.path))
    second = await offline("Give an example of that.", HISTORY)

    assert first == second == ["Give an example of harm caused by confabulation."]
    assert online.calls == 1
    assert offline.hits == 1


async def test_offline_miss_raises(tmp_path: Path) -> None:
    with pytest.raises(CacheMissError):
        await _planner(None, TextCache(tmp_path / "p.jsonl"))("Give an example?", HISTORY)


async def test_first_message_single_query_keeps_the_question(tmp_path: Path) -> None:
    provider = _Provider("What is the GOVERN function?")

    queries = await _planner(provider, TextCache(tmp_path / "p.jsonl"))("What is GOVERN?", [])

    assert queries == ["What is GOVERN?"]
    assert provider.calls == 1
