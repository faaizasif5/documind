"""Tracing with a recording tracer: spans, usage, outcomes and privacy (no API calls)."""

import asyncio
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest

from app.api.routes import chat as chat_route
from app.core.auth import CurrentUser, get_current_user
from app.core.config import Settings, get_settings
from app.core.exceptions import CompletionTruncatedError
from app.db.session import get_db_session, get_session_factory
from app.main import create_app
from app.services.agent_tools import AGENT_TOOLS, ToolResult
from app.services.providers.base import (
    AgentMessage,
    TokenUsage,
    ToolCall,
    ToolCompletion,
    ToolSpec,
)
from app.services.retrieval import RetrievedChunk
from app.services.tracing import (
    AttributeValue,
    NoopTracer,
    Outcome,
    SpanKind,
    TracedCompletionProvider,
    TracedToolbox,
    get_tracer,
    trace_stream,
    traced,
)

USER = uuid.UUID("00000000-0000-4000-8000-000000000001")
QUESTION = "SECRET-QUESTION about salaries?"
PASSAGE = "SECRET-PASSAGE text"
FILENAME = "SECRET-FILE.pdf"
ANSWER = "SECRET-ANSWER [Source 1]."


@dataclass
class RecordedSpan:
    name: str
    kind: SpanKind
    model: str | None
    attributes: dict[str, AttributeValue] = field(default_factory=dict)
    usage: TokenUsage | None = None
    ends: list[str | None] = field(default_factory=list)

    def update(self, **attributes: AttributeValue) -> None:
        self.attributes.update(attributes)

    def record_usage(self, usage: TokenUsage) -> None:
        self.usage = usage

    def end(self, error: str | None = None) -> None:
        self.ends.append(error)


@dataclass
class RecordedTrace:
    user_id: uuid.UUID
    spans: list[RecordedSpan] = field(default_factory=list)
    attributes: dict[str, AttributeValue] = field(default_factory=dict)
    outcomes: list[Outcome] = field(default_factory=list)

    def start_span(self, name: str, kind: SpanKind, model: str | None = None) -> RecordedSpan:
        span = RecordedSpan(name, kind, model)
        self.spans.append(span)
        return span

    def update(self, **attributes: AttributeValue) -> None:
        self.attributes.update(attributes)

    def end(self, outcome: Outcome) -> None:
        self.outcomes.append(outcome)


class RecordingTracer:
    def __init__(self) -> None:
        self.traces: list[RecordedTrace] = []

    def start_trace(self, name: str, user_id: uuid.UUID) -> RecordedTrace:
        trace = RecordedTrace(user_id)
        self.traces.append(trace)
        return trace


class _Completion:
    def __init__(self, *, plan: str = "q", fail: Exception | None = None, delay: float = 0) -> None:
        self._plan = plan
        self._fail = fail
        self._delay = delay

    async def stream_completion(self, system_prompt: str, user_prompt: str) -> AsyncIterator[str]:
        async for item in self.stream_with_usage(system_prompt, user_prompt):
            if isinstance(item, str):
                yield item

    async def stream_with_usage(
        self, system_prompt: str, user_prompt: str
    ) -> AsyncIterator[str | TokenUsage]:
        if user_prompt.endswith("Search queries:"):
            yield self._plan
            yield TokenUsage(50, 5)
            return
        yield ANSWER
        await asyncio.sleep(self._delay)
        if self._fail is not None:
            raise self._fail
        yield TokenUsage(900, 40)


class _Embedder:
    def __init__(self, fail: Exception | None = None) -> None:
        self._fail = fail

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return []

    async def embed_query(self, text: str) -> list[float]:
        if self._fail is not None:
            raise self._fail
        return [0.1]


class _ToolModel:
    def __init__(self, *turns: ToolCompletion | Exception) -> None:
        self._turns = list(turns)

    async def complete_with_tools(
        self, messages: Sequence[AgentMessage], tools: Sequence[ToolSpec]
    ) -> ToolCompletion:
        turn = self._turns.pop(0)
        if isinstance(turn, Exception):
            raise turn
        return turn


def _chunk() -> RetrievedChunk:
    return RetrievedChunk(
        document_id=uuid.uuid4(),
        filename=FILENAME,
        page_number=1,
        chunk_index=0,
        content=PASSAGE,
    )


class _Toolbox:
    def __init__(self, *_args: Any) -> None:
        pass

    @property
    def specs(self) -> Sequence[ToolSpec]:
        return AGENT_TOOLS

    async def run(self, call: ToolCall) -> ToolResult:
        return ToolResult(PASSAGE, [_chunk()])


class _NoSession:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *_exc: object) -> None:
        return None


async def _ask(
    monkeypatch: pytest.MonkeyPatch,
    *,
    mode: str = "simple",
    completion: _Completion | None = None,
    embedder: _Embedder | None = None,
    tools: _ToolModel | None = None,
    deadline: float = 30,
) -> tuple[httpx.Response, RecordedTrace]:
    async def retrieve(*_a: Any, **_k: Any) -> list[RetrievedChunk]:
        return [_chunk()]

    async def user() -> CurrentUser:
        return CurrentUser(id=USER)

    async def db() -> AsyncIterator[None]:
        yield None

    def settings() -> Settings:
        return get_settings().model_copy(update={"chat_deadline_seconds": deadline})

    monkeypatch.setattr(chat_route, "get_embedding_provider", lambda _s: embedder or _Embedder())
    monkeypatch.setattr(
        chat_route, "get_completion_provider", lambda _s: completion or _Completion()
    )
    monkeypatch.setattr(chat_route, "get_tool_calling_provider", lambda _s: tools)
    monkeypatch.setattr(chat_route, "AgentToolbox", _Toolbox)
    monkeypatch.setattr(chat_route, "retrieve_chunks", retrieve)
    tracer = RecordingTracer()
    app = create_app()
    app.dependency_overrides[get_current_user] = user
    app.dependency_overrides[get_db_session] = db
    app.dependency_overrides[get_session_factory] = lambda: _NoSession
    app.dependency_overrides[get_settings] = settings
    app.dependency_overrides[get_tracer] = lambda: tracer
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test/api/v1") as client:
        response = await client.post("/chat", json={"question": QUESTION, "mode": mode})
    [trace] = tracer.traces
    return response, trace


def _all_ended_once(trace: RecordedTrace) -> bool:
    return len(trace.outcomes) == 1 and all(len(span.ends) == 1 for span in trace.spans)


async def test_simple_question_records_each_step_and_its_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, trace = await _ask(monkeypatch)

    assert [(span.name, span.kind) for span in trace.spans] == [
        ("plan", "generation"),
        ("embed_query", "embedding"),
        ("retrieve", "retrieval"),
        ("answer", "generation"),
    ]
    assert [span.usage for span in trace.spans] == [
        TokenUsage(50, 5),
        None,
        None,
        TokenUsage(900, 40),
    ]
    assert trace.spans[0].model == get_settings().groq_completion_model
    assert trace.spans[2].attributes == {"queries": 1, "chunks": 1}
    assert trace.attributes["mode"] == "simple"
    assert trace.attributes["seconds_to_first_token"] >= 0  # type: ignore[operator]
    assert trace.user_id == USER
    assert trace.outcomes == ["ok"]
    assert _all_ended_once(trace)


async def test_agent_question_records_turns_and_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    call = ToolCall("c1", "search_documents", {"query": QUESTION}, "{}")
    tools = _ToolModel(
        ToolCompletion(tool_calls=(call,), prompt_tokens=400, completion_tokens=20),
        ToolCompletion(text="DONE", prompt_tokens=700, completion_tokens=2),
    )
    _, trace = await _ask(monkeypatch, mode="agent", tools=tools)

    assert [span.name for span in trace.spans] == [
        "agent_turn",
        "search_documents",
        "agent_turn",
        "answer",
    ]
    assert trace.spans[0].usage == TokenUsage(400, 20)
    assert trace.spans[0].attributes == {"tool_calls": 1}
    assert trace.spans[1].attributes == {"chunks": 1, "rejected": False}
    assert trace.attributes["mode"] == "agent"
    assert trace.outcomes == ["ok"]
    assert _all_ended_once(trace)


async def test_agent_failure_is_visible_with_its_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    _, trace = await _ask(monkeypatch, mode="agent", tools=_ToolModel(RuntimeError("SECRET")))

    assert [span.name for span in trace.spans] == [
        "agent_turn",
        "embed_query",
        "retrieve",
        "answer",
    ]
    assert trace.spans[0].ends == ["RuntimeError"]
    assert trace.attributes["agent_fallback"] is True
    assert trace.outcomes == ["ok"]
    assert _all_ended_once(trace)


async def test_traces_hold_no_question_answer_filename_or_document_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    call = ToolCall("c1", "search_documents", {"query": QUESTION}, QUESTION)
    odd = ToolCall("c2", QUESTION, {}, "{}")
    recorded = [
        (await _ask(monkeypatch))[1],
        (
            await _ask(
                monkeypatch,
                mode="agent",
                tools=_ToolModel(ToolCompletion(tool_calls=(call, odd)), ToolCompletion("DONE")),
            )
        )[1],
        (await _ask(monkeypatch, completion=_Completion(fail=RuntimeError(PASSAGE))))[1],
    ]
    assert "SECRET" not in repr(recorded)
    assert "unknown_tool" in [span.name for span in recorded[1].spans]


async def test_embedding_failure_ends_the_trace_before_the_stream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response, trace = await _ask(monkeypatch, embedder=_Embedder(fail=RuntimeError("x")))

    assert response.status_code == 502
    assert trace.spans[-1].ends == ["RuntimeError"]
    assert trace.outcomes == ["error"]
    assert _all_ended_once(trace)


async def test_answer_failure_is_an_error_outcome(monkeypatch: pytest.MonkeyPatch) -> None:
    _, trace = await _ask(monkeypatch, completion=_Completion(fail=RuntimeError("x")))

    assert trace.spans[-1].ends == ["RuntimeError"]
    assert trace.outcomes == ["error"]


async def test_truncated_answer_is_marked_but_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    _, trace = await _ask(monkeypatch, completion=_Completion(fail=CompletionTruncatedError()))

    assert trace.spans[-1].ends == ["CompletionTruncatedError"]
    assert trace.outcomes == ["ok"]


async def test_deadline_ends_the_answer_span_and_the_trace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, trace = await _ask(monkeypatch, completion=_Completion(delay=60), deadline=0.3)

    assert trace.spans[-1].ends == ["CancelledError"]
    assert trace.outcomes == ["error"]
    assert _all_ended_once(trace)


async def test_time_to_first_token_includes_the_work_before_streaming(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class SlowEmbedder(_Embedder):
        async def embed_query(self, text: str) -> list[float]:
            await asyncio.sleep(0.2)
            return await super().embed_query(text)

    _, trace = await _ask(monkeypatch, embedder=SlowEmbedder())

    assert trace.attributes["seconds_to_first_token"] >= 0.15  # type: ignore[operator]


async def test_a_closed_stream_is_cancelled() -> None:
    async def events() -> AsyncIterator[str]:
        yield "event: token\ndata: {}\n\n"
        yield "never read"

    trace = RecordedTrace(USER)
    stream = trace_stream(events(), trace, started=0.0)
    await anext(stream)
    await stream.aclose()  # type: ignore[attr-defined]

    assert trace.outcomes == ["cancelled"]


async def test_provider_without_usage_still_works() -> None:
    class Plain:
        async def stream_completion(
            self, system_prompt: str, user_prompt: str
        ) -> AsyncIterator[str]:
            yield "a"
            yield "b"

    trace = RecordedTrace(USER)
    provider = TracedCompletionProvider(Plain(), trace, "answer", "m")

    assert [delta async for delta in provider.stream_completion("s", "u")] == ["a", "b"]
    assert trace.spans[0].usage is None
    assert trace.spans[0].ends == [None]


async def test_rejected_tool_call_is_marked() -> None:
    class Rejecting(_Toolbox):
        async def run(self, call: ToolCall) -> ToolResult:
            return ToolResult("Error: nope")

    trace = RecordedTrace(USER)
    await TracedToolbox(Rejecting(), trace).run(ToolCall("c", "read_page", {}, "{}"))

    assert trace.spans[0].attributes == {"chunks": 0, "rejected": True}


def test_noop_tracer_accepts_everything() -> None:
    trace = NoopTracer().start_trace("chat", USER)
    trace.update(mode="simple")
    with traced(trace, "answer", "generation", "m") as span:
        span.update(chunks=1)
        span.record_usage(TokenUsage(1, 2))
    trace.end("ok")


def test_tracing_is_off_by_default() -> None:
    assert isinstance(get_tracer(get_settings()), NoopTracer)
