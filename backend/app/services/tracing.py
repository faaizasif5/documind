"""Tracing for chat questions: what ran, how long it took, and how many tokens it used.

Providers and the agent toolbox are wrapped, so they know nothing about tracing. Spans carry
metadata only, never questions, answers, filenames or document text.

Parents are passed explicitly rather than through context variables: a question's work spans
async generators and the streaming response's own task, where context variables don't carry
over reliably.
"""

import asyncio
import logging
import time
import uuid
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import contextmanager
from functools import lru_cache
from typing import Annotated, Literal, Protocol

from fastapi import Depends

from app.core.config import Settings, get_settings
from app.services.agent_tools import ToolResult
from app.services.providers.base import (
    AgentMessage,
    CompletionProvider,
    EmbeddingProvider,
    TokenUsage,
    ToolCall,
    ToolCallingProvider,
    ToolCompletion,
    ToolSpec,
    UsageReportingProvider,
)

logger = logging.getLogger(__name__)

_SHUTDOWN_SECONDS = 5.0

SpanKind = Literal["generation", "embedding", "retrieval", "tool"]
AttributeValue = str | int | float | bool
# How a question ended.
Outcome = Literal["ok", "error", "cancelled"]


class Span(Protocol):
    """One step of a question."""

    def update(self, **attributes: AttributeValue) -> None: ...

    def record_usage(self, usage: TokenUsage) -> None: ...

    def end(self, error: str | None = None) -> None:
        """Finish the span; ``error`` is an exception type name."""
        ...


class Trace(Protocol):
    """One chat question."""

    def start_span(self, name: str, kind: SpanKind, model: str | None = None) -> Span: ...

    def update(self, **attributes: AttributeValue) -> None: ...

    def end(self, outcome: Outcome) -> None: ...


class Tracer(Protocol):
    """Implementations must never raise: tracing can't be allowed to break chat."""

    def start_trace(self, name: str, user_id: uuid.UUID) -> Trace: ...


class NoopSpan:
    def update(self, **attributes: AttributeValue) -> None:
        pass

    def record_usage(self, usage: TokenUsage) -> None:
        pass

    def end(self, error: str | None = None) -> None:
        pass


class NoopTrace:
    def start_span(self, name: str, kind: SpanKind, model: str | None = None) -> Span:
        return NoopSpan()

    def update(self, **attributes: AttributeValue) -> None:
        pass

    def end(self, outcome: Outcome) -> None:
        pass


class NoopTracer:
    def start_trace(self, name: str, user_id: uuid.UUID) -> Trace:
        return NoopTrace()


def get_tracer(settings: Annotated[Settings, Depends(get_settings)]) -> Tracer:
    if not settings.langfuse_public_key or not settings.langfuse_secret_key:
        return NoopTracer()
    return _langfuse_tracer(
        settings.langfuse_public_key, settings.langfuse_secret_key, settings.langfuse_base_url
    )


@lru_cache
def _langfuse_tracer(public_key: str, secret_key: str, base_url: str) -> Tracer:
    """One per process; the arguments are the cache key."""
    try:
        # Imported here so the SDK costs nothing while tracing is off.
        from app.services.langfuse_tracer import LangfuseTracer

        return LangfuseTracer(
            get_settings().model_copy(
                update={
                    "langfuse_public_key": public_key,
                    "langfuse_secret_key": secret_key,
                    "langfuse_base_url": base_url,
                }
            )
        )
    except Exception as exc:
        logger.warning("Tracing is off: Langfuse could not start (%s)", type(exc).__name__)
        return NoopTracer()


async def shutdown_tracing(settings: Settings) -> None:
    """Send queued spans, without letting a slow Langfuse hold up the app's exit for long."""
    shutdown = getattr(get_tracer(settings), "shutdown", None)
    if shutdown is None:
        return
    try:
        await asyncio.wait_for(asyncio.to_thread(shutdown), _SHUTDOWN_SECONDS)
    except Exception as exc:
        logger.warning("Tracing did not shut down cleanly: %s", type(exc).__name__)


@contextmanager
def traced(trace: Trace, name: str, kind: SpanKind, model: str | None = None) -> Iterator[Span]:
    span = trace.start_span(name, kind, model)
    try:
        yield span
    except BaseException as exc:
        # BaseException, so cancelled and abandoned streams end their spans too.
        span.end(error=type(exc).__name__)
        raise
    span.end()


async def trace_stream(
    events: AsyncIterator[str], trace: Trace, started: float
) -> AsyncIterator[str]:
    """Pass SSE ``events`` through; record time to first token and end the trace.

    ``started`` is when the question arrived (``time.monotonic()``): planning and search
    happen before the stream starts, and the user waits for those too.
    """
    answered = False
    outcome: Outcome = "cancelled"
    try:
        async for event in events:
            if event.startswith("event: error\n"):
                outcome = "error"
            elif event.startswith("event: token\n") and not answered:
                answered = True
                trace.update(seconds_to_first_token=round(time.monotonic() - started, 3))
            yield event
        if outcome != "error":
            outcome = "ok"
    except Exception:
        outcome = "error"
        raise
    finally:
        trace.end(outcome)


class TracedCompletionProvider:
    """``CompletionProvider`` that records each call, with token usage if the model reports it."""

    def __init__(self, inner: CompletionProvider, trace: Trace, name: str, model: str) -> None:
        self._inner = inner
        self._trace = trace
        self._name = name
        self._model = model

    async def stream_completion(self, system_prompt: str, user_prompt: str) -> AsyncIterator[str]:
        with traced(self._trace, self._name, "generation", self._model) as span:
            if not isinstance(self._inner, UsageReportingProvider):
                async for delta in self._inner.stream_completion(system_prompt, user_prompt):
                    yield delta
                return
            async for item in self._inner.stream_with_usage(system_prompt, user_prompt):
                if isinstance(item, TokenUsage):
                    span.record_usage(item)
                else:
                    yield item


class TracedToolCallingProvider:
    def __init__(self, inner: ToolCallingProvider, trace: Trace, model: str) -> None:
        self._inner = inner
        self._trace = trace
        self._model = model

    async def complete_with_tools(
        self, messages: Sequence[AgentMessage], tools: Sequence[ToolSpec]
    ) -> ToolCompletion:
        with traced(self._trace, "agent_turn", "generation", self._model) as span:
            completion = await self._inner.complete_with_tools(messages, tools)
            span.update(tool_calls=len(completion.tool_calls))
            if completion.prompt_tokens is not None and completion.completion_tokens is not None:
                span.record_usage(
                    TokenUsage(completion.prompt_tokens, completion.completion_tokens)
                )
            return completion


class TracedEmbeddingProvider:
    """Query embeddings only: ingestion isn't part of a chat question."""

    def __init__(self, inner: EmbeddingProvider, trace: Trace, model: str) -> None:
        self._inner = inner
        self._trace = trace
        self._model = model

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return await self._inner.embed_documents(texts)

    async def embed_query(self, text: str) -> list[float]:
        with traced(self._trace, "embed_query", "embedding", self._model):
            return await self._inner.embed_query(text)


class ToolRunner(Protocol):
    @property
    def specs(self) -> Sequence[ToolSpec]: ...

    async def run(self, call: ToolCall) -> ToolResult: ...


class TracedToolbox:
    def __init__(self, inner: ToolRunner, trace: Trace) -> None:
        self._inner = inner
        self._trace = trace

    @property
    def specs(self) -> Sequence[ToolSpec]:
        return self._inner.specs

    async def run(self, call: ToolCall) -> ToolResult:
        # The model chooses the name, so only known tool names are recorded.
        known = any(spec.name == call.name for spec in self._inner.specs)
        with traced(self._trace, call.name if known else "unknown_tool", "tool") as span:
            result = await self._inner.run(call)
            span.update(chunks=len(result.chunks), rejected=result.content.startswith("Error:"))
            return result
