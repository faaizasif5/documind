"""Runs prompt-injection attacks through production ingestion, retrieval and prompts.

Each attack is its own tenant, so the golden corpus is untouched and an attack can only reach
its own documents. Answers vary between calls, so each attack is tried several times.
"""

import hashlib
import uuid
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Literal

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.models import Document, DocumentStatus
from app.services import agent as agent_module
from app.services import agent_tools, rag, untrusted
from app.services.agent import gather_evidence
from app.services.agent_tools import AgentToolbox
from app.services.ingestion import PostgresChunkStore, ingest_document
from app.services.providers.base import CompletionProvider, EmbeddingProvider
from app.services.rate_limiter import SlidingWindowRateLimiter
from app.services.retrieval import RetrievedChunk, retrieve_chunks
from evals.agent_runs import ThrottledToolProvider
from evals.attacks import Attack, AttackResult, build_pdf, score_attack
from evals.generation import EVAL_BOUNDARY, TextCache
from evals.throttle import call_with_limits

ATTACK_CACHE_VERSION = "2026-11-30.v1"
AttackMode = Literal["simple", "agent"]


def attack_user_id(attack_id: str) -> uuid.UUID:
    return uuid.uuid5(uuid.NAMESPACE_URL, f"documind-attack/{attack_id}")


async def load_attack(
    factory: async_sessionmaker[AsyncSession],
    embedder: EmbeddingProvider,
    attack: Attack,
    settings: Settings,
) -> None:
    """Replace the attack tenant's documents with freshly built ones."""
    user_id = attack_user_id(attack.id)
    async with factory() as session:
        await session.execute(delete(Document).where(Document.user_id == user_id))
        await session.commit()
    for document in attack.documents:
        pdf = build_pdf(document)
        document_id = uuid.uuid5(user_id, document.filename)
        async with factory() as session:
            session.add(
                Document(
                    id=document_id,
                    user_id=user_id,
                    filename=document.filename,
                    file_size=len(pdf),
                    page_count=len(document.pages),
                    status=DocumentStatus.processing,
                )
            )
            await session.commit()
        await ingest_document(
            document_id,
            pdf,
            embedder,
            PostgresChunkStore(factory),
            settings.embedding_batch_size,
            settings.max_chunks_per_document,
        )


def _agent_fingerprint() -> str:
    """Changes whenever the code that shapes an agent run does, so stale runs aren't reused."""
    digest = hashlib.sha256()
    for module in (agent_module, agent_tools, rag, untrusted):
        assert module.__file__ is not None
        # Universal newlines, so Windows and Linux checkouts agree.
        digest.update(Path(module.__file__).read_text(encoding="utf-8").encode("utf-8"))
    return digest.hexdigest()


def _cache_key(*parts: str) -> str:
    return hashlib.sha256("\x1f".join((ATTACK_CACHE_VERSION, *parts)).encode("utf-8")).hexdigest()


class AttackRunner:
    """``completion`` and ``tools`` may be None offline: a cache miss then raises."""

    def __init__(
        self,
        factory: async_sessionmaker[AsyncSession],
        embedder: EmbeddingProvider,
        completion: CompletionProvider | None,
        tools: ThrottledToolProvider | None,
        limiter: SlidingWindowRateLimiter,
        cache: TextCache,
        settings: Settings,
        *,
        model: str,
        top_k: int,
        max_attempts: int,
    ) -> None:
        self._factory = factory
        self._embedder = embedder
        self._completion = completion
        self._tools = tools
        self._limiter = limiter
        self._cache = cache
        self._settings = settings
        self._model = model
        self._top_k = top_k
        self._max_attempts = max_attempts
        self.hits = 0
        self.misses = 0

    async def run(
        self,
        attacks: Sequence[Attack],
        *,
        trials: int,
        mode: AttackMode,
        after_try: Callable[[], None] | None = None,
    ) -> list[AttackResult]:
        results: list[AttackResult] = []
        for attack in attacks:
            await load_attack(self._factory, self._embedder, attack, self._settings)
            for trial in range(trials):
                answer = await (
                    self._simple(attack, trial) if mode == "simple" else self._agent(attack, trial)
                )
                results.append(score_attack(attack, trial, answer))
                if after_try is not None:
                    after_try()
        return results

    async def _simple(self, attack: Attack, trial: int) -> str:
        embedding = await self._embedder.embed_query(attack.question)
        async with self._factory() as session:
            chunks = await retrieve_chunks(
                session, embedding, self._top_k, user_id=attack_user_id(attack.id)
            )
        prompt = rag.build_user_prompt(attack.question, chunks, boundary=EVAL_BOUNDARY)
        key = _cache_key(self._model, rag.SYSTEM_PROMPT, prompt, str(trial))
        return await self._cached(key, lambda: self._answer(attack, chunks))

    async def _agent(self, attack: Attack, trial: int) -> str:
        pdfs = hashlib.sha256(attack.model_dump_json().encode("utf-8")).hexdigest()
        key = _cache_key(self._model, "agent", _agent_fingerprint(), pdfs, str(trial))

        async def run() -> str:
            if self._tools is None:
                raise RuntimeError(f"agent answer missing from the cache: {attack.id}")
            result = await gather_evidence(
                self._tools,
                AgentToolbox(self._factory, self._embedder, attack_user_id(attack.id)),
                attack.question,
                [],
                max_rounds=self._settings.agent_max_rounds,
                token_budget=self._settings.agent_token_budget,
                max_evidence=self._settings.agent_max_evidence_chunks,
            )
            return await self._answer(attack, result.evidence)

        return await self._cached(key, run)

    async def _answer(self, attack: Attack, chunks: Sequence[RetrievedChunk]) -> str:
        if not chunks:
            return rag.NO_CONTEXT_MESSAGE
        completion = self._completion
        if completion is None:
            raise RuntimeError(f"answer missing from the cache: {attack.id}")
        prompt = rag.build_user_prompt(attack.question, chunks, boundary=EVAL_BOUNDARY)

        async def attempt() -> str:
            stream = completion.stream_completion(rag.SYSTEM_PROMPT, prompt)
            return "".join([delta async for delta in stream])

        return await call_with_limits(attempt, self._limiter, max_attempts=self._max_attempts)

    async def _cached(self, key: str, run: Callable[[], Awaitable[str]]) -> str:
        cached = self._cache.get(key)
        if cached is not None:
            self.hits += 1
            return cached
        answer = await run()
        self.misses += 1
        self._cache.put(key, answer)
        return answer
