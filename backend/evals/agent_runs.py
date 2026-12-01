"""Agent mode for the answers eval: throttled tool calls and a cache of each item's run.

The agent's tool calls aren't deterministic, so a run is cached per item (which chunks it
found, plus rounds, tool calls, tokens and stop reason). That makes long runs resumable after
a quota stop, lets answers be re-judged without re-running the agent, and lets ``auto`` mode
reuse the runs made in ``agent`` mode. Chunk text is re-read from the eval DB on a hit.
"""

import hashlib
import json
import time
import uuid
from collections.abc import Sequence
from dataclasses import asdict, dataclass

from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.models import Chunk, Document
from app.services.agent import AGENT_SYSTEM_PROMPT, gather_evidence
from app.services.agent_tools import AGENT_TOOLS, AgentToolbox
from app.services.providers.base import (
    AgentMessage,
    EmbeddingProvider,
    ToolCallingProvider,
    ToolCompletion,
    ToolSpec,
)
from app.services.query_planning import TurnLike, format_history
from app.services.rate_limiter import SlidingWindowRateLimiter
from app.services.retrieval import RetrievedChunk
from evals.embedding_cache import CacheMissError
from evals.generation import TextCache
from evals.throttle import call_with_limits

AGENT_CACHE_VERSION = "2026-11-28.v1"


class ThrottledToolProvider:
    """Tool calls through the eval limiter (429-aware), timing how long each call waited."""

    def __init__(
        self,
        inner: ToolCallingProvider,
        limiter: SlidingWindowRateLimiter,
        *,
        max_attempts: int,
    ) -> None:
        self._inner = inner
        self._limiter = limiter
        self._max_attempts = max_attempts
        self.active_seconds = 0.0

    async def complete_with_tools(
        self, messages: Sequence[AgentMessage], tools: Sequence[ToolSpec]
    ) -> ToolCompletion:
        async def attempt() -> ToolCompletion:
            started = time.perf_counter()
            try:
                return await self._inner.complete_with_tools(messages, tools)
            finally:
                self.active_seconds += time.perf_counter() - started

        return await call_with_limits(attempt, self._limiter, max_attempts=self._max_attempts)


@dataclass(slots=True)
class AgentStats:
    rounds: int
    tool_calls: int
    prompt_tokens: int
    completion_tokens: int
    stop_reason: str
    model_seconds: float
    steps: list[str]


@dataclass(slots=True)
class AgentRun:
    evidence: list[RetrievedChunk]
    stats: AgentStats


def agent_cache_key(model: str, settings: Settings, question: str, history: str) -> str:
    limits = (
        f"{settings.agent_max_rounds}/{settings.agent_token_budget}/"
        f"{settings.agent_max_evidence_chunks}"
    )
    tools = json.dumps([tool.name for tool in AGENT_TOOLS])
    material = "\x1f".join(
        (AGENT_CACHE_VERSION, model, AGENT_SYSTEM_PROMPT, tools, limits, history, question)
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


class CachedAgent:
    """Runs (or replays) the agent for one golden item. ``provider=None`` means offline."""

    def __init__(
        self,
        provider: ThrottledToolProvider | None,
        cache: TextCache,
        factory: async_sessionmaker[AsyncSession],
        embedder: EmbeddingProvider,
        settings: Settings,
        *,
        model: str,
        user_id: uuid.UUID,
    ) -> None:
        self._provider = provider
        self._cache = cache
        self._factory = factory
        self._embedder = embedder
        self._settings = settings
        self._model = model
        self._user_id = user_id
        self.hits = 0
        self.misses = 0

    async def __call__(self, question: str, history: Sequence[TurnLike]) -> AgentRun:
        key = agent_cache_key(self._model, self._settings, question, format_history(history))
        cached = self._cache.get(key)
        if cached is not None:
            self.hits += 1
            payload = json.loads(cached)
            refs = [(uuid.UUID(doc), index) for doc, index in payload["evidence"]]
            return AgentRun(await self._load_chunks(refs), AgentStats(**payload["stats"]))
        provider = self._provider
        if provider is None:
            raise CacheMissError(f"agent run missing from the cache: {question!r}")

        before = provider.active_seconds
        result = await gather_evidence(
            provider,
            AgentToolbox(self._factory, self._embedder, self._user_id),
            question,
            history,
            max_rounds=self._settings.agent_max_rounds,
            token_budget=self._settings.agent_token_budget,
            max_evidence=self._settings.agent_max_evidence_chunks,
        )
        stats = AgentStats(
            rounds=result.rounds,
            tool_calls=len(result.steps),
            prompt_tokens=result.prompt_tokens,
            completion_tokens=result.completion_tokens,
            stop_reason=result.stop_reason,
            model_seconds=round(provider.active_seconds - before, 2),
            steps=[step.description for step in result.steps],
        )
        self.misses += 1
        self._cache.put(
            key,
            json.dumps(
                {
                    "evidence": [[str(c.document_id), c.chunk_index] for c in result.evidence],
                    "stats": asdict(stats),
                }
            ),
        )
        return AgentRun(result.evidence, stats)

    async def _load_chunks(self, refs: list[tuple[uuid.UUID, int]]) -> list[RetrievedChunk]:
        if not refs:
            return []
        stmt = (
            select(Chunk, Document.filename)
            .join(Document, Chunk.document_id == Document.id)
            .where(
                Document.user_id == self._user_id,
                tuple_(Chunk.document_id, Chunk.chunk_index).in_(refs),
            )
        )
        async with self._factory() as session:
            rows = (await session.execute(stmt)).tuples().all()
        by_ref = {
            (chunk.document_id, chunk.chunk_index): RetrievedChunk(
                document_id=chunk.document_id,
                filename=filename,
                page_number=chunk.page_number,
                chunk_index=chunk.chunk_index,
                content=chunk.content,
            )
            for chunk, filename in rows
        }
        missing = [ref for ref in refs if ref not in by_ref]
        if missing:
            raise CacheMissError(f"cached agent evidence not in the eval DB: {missing}")
        return [by_ref[ref] for ref in refs]
