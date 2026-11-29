"""Tracing for chat questions: what ran, how long it took, and how many tokens it used.

Providers and the agent toolbox are wrapped, so they know nothing about tracing. Spans carry
metadata only, never questions, answers, filenames or document text.

Parents are passed explicitly rather than through context variables: a question's work spans
async generators and the streaming response's own task, where context variables don't carry
over reliably.
"""

import time
import uuid
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import contextmanager
from typing import Literal, Protocol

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


def get_tracer() -> Tracer:
    return NoopTracer()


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


async def trace_stream(events: AsyncIterator[str], trace: Trace) -> AsyncIterator[str]:
    """Pass SSE ``events`` through; record time to first token and end the trace."""
    started = time.monotonic()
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
