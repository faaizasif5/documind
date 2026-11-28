"""Cached query planning for evals, built on the production planner.

Uses the same prompt, parsing and single-query rule as ``app.services.query_planning``. Plans
are cached by (model, prompt) and committed, so offline CI retrieval runs reuse them without
any API call.
"""

import hashlib
from collections.abc import Sequence

from app.services.providers.base import CompletionProvider
from app.services.query_planning import (
    PLAN_SYSTEM_PROMPT,
    TurnLike,
    build_plan_prompt,
    finalize_plan,
    parse_plan,
)
from app.services.rate_limiter import SlidingWindowRateLimiter
from evals.embedding_cache import CacheMissError
from evals.generation import TextCache
from evals.throttle import call_with_limits

PLAN_CACHE_VERSION = "2026-11-28.v1"


def plan_cache_key(model: str, prompt: str) -> str:
    material = "\x1f".join((PLAN_CACHE_VERSION, model, PLAN_SYSTEM_PROMPT, prompt))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


class CachedPlanner:
    """Search queries for a golden item. ``provider=None`` means offline: misses fail."""

    def __init__(
        self,
        provider: CompletionProvider | None,
        cache: TextCache,
        limiter: SlidingWindowRateLimiter,
        *,
        model: str,
        max_attempts: int,
    ) -> None:
        self._provider = provider
        self._cache = cache
        self._limiter = limiter
        self._model = model
        self._max_attempts = max_attempts
        self.hits = 0
        self.misses = 0

    async def __call__(self, question: str, history: Sequence[TurnLike]) -> list[str]:
        prompt = build_plan_prompt(question, history)
        key = plan_cache_key(self._model, prompt)
        cached = self._cache.get(key)
        if cached is not None:
            self.hits += 1
            return finalize_plan(question, history, parse_plan(cached))
        provider = self._provider
        if provider is None:
            raise CacheMissError(f"query plan missing from the cache: {question!r}")

        async def attempt() -> str:
            return "".join(
                [delta async for delta in provider.stream_completion(PLAN_SYSTEM_PROMPT, prompt)]
            )

        text = await call_with_limits(attempt, self._limiter, max_attempts=self._max_attempts)
        self.misses += 1
        self._cache.put(key, text)
        return finalize_plan(question, history, parse_plan(text))
