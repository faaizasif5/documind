"""Agent mode through /chat: step events, the auto rule, and every fallback (no API calls)."""

import uuid
from collections.abc import AsyncIterator, Sequence
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes import chat as chat_route
from app.core.auth import CurrentUser, get_current_user
from app.db.session import get_db_session, get_session_factory
from app.main import create_app
from app.services.agent import FALLBACK_STEP, stream_agent_chat
from app.services.agent_tools import AGENT_TOOLS, ToolResult
from app.services.providers.base import AgentMessage, ToolCall, ToolCompletion, ToolSpec
from app.services.retrieval import RetrievedChunk

DOC = uuid.uuid4()


def _chunk(page: int) -> RetrievedChunk:
    return RetrievedChunk(
        document_id=DOC, filename="a.pdf", page_number=page, chunk_index=page, content="text"
    )


class _Completion:
    """Plans with ``plan`` and answers with a fixed text, recording every prompt."""

    def __init__(self, plan: str = "") -> None:
        self._plan = plan
        self.prompts: list[str] = []

    async def stream_completion(self, system_prompt: str, user_prompt: str) -> AsyncIterator[str]:
        self.prompts.append(user_prompt)
        yield self._plan if user_prompt.endswith("Search queries:") else "Answer [Source 1]."


class _ToolModel:
    def __init__(self, *turns: ToolCompletion, error: Exception | None = None) -> None:
        self._turns = list(turns)
        self._error = error

    async def complete_with_tools(
        self, messages: Sequence[AgentMessage], tools: Sequence[ToolSpec]
    ) -> ToolCompletion:
        if self._error is not None:
            raise self._error
        return self._turns.pop(0)


class _Toolbox:
    def __init__(self, *_args: Any, **_kwargs: Any) -> None:
        pass

    @property
    def specs(self) -> Sequence[ToolSpec]:
        return AGENT_TOOLS

    async def run(self, call: ToolCall) -> ToolResult:
        return ToolResult("excerpt", [_chunk(7)])


class _Embedder:
    def __init__(self) -> None:
        self.queries: list[str] = []

    async def embed_query(self, text: str) -> list[float]:
        self.queries.append(text)
        return [0.1]


class _NoSession:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *_exc: object) -> None:
        return None


SEARCH = ToolCall(
    id="c1", name="search_documents", arguments={"query": "x"}, raw_arguments='{"query":"x"}'
)
DONE = ToolCompletion(text="DONE")


def _app() -> FastAPI:
    app = create_app()

    async def _db() -> AsyncIterator[None]:
        yield None

    async def _user() -> CurrentUser:
        return CurrentUser(id=uuid.uuid4())

    app.dependency_overrides[get_db_session] = _db
    app.dependency_overrides[get_session_factory] = lambda: _NoSession
    app.dependency_overrides[get_current_user] = _user
    return app


def _post(
    monkeypatch: pytest.MonkeyPatch,
    body: dict[str, Any],
    *,
    completion: _Completion,
    tool_model: _ToolModel | None,
) -> tuple[str, _Embedder]:
    embedder = _Embedder()
    monkeypatch.setattr(chat_route, "get_embedding_provider", lambda _s: embedder)
    monkeypatch.setattr(chat_route, "get_completion_provider", lambda _s: completion)
    monkeypatch.setattr(chat_route, "get_tool_calling_provider", lambda _s: tool_model)
    monkeypatch.setattr(chat_route, "AgentToolbox", _Toolbox)

    async def _retrieve(*_a: Any, **_k: Any) -> list[RetrievedChunk]:
        return [_chunk(1)]

    monkeypatch.setattr(chat_route, "retrieve_chunks", _retrieve)
    response = TestClient(_app()).post("/api/v1/chat", json=body)
    assert response.status_code == 200
    return response.text, embedder


def test_agent_mode_streams_steps_then_answers_from_the_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    completion = _Completion()

    text, embedder = _post(
        monkeypatch,
        {"question": "q?", "mode": "agent"},
        completion=completion,
        tool_model=_ToolModel(ToolCompletion(tool_calls=(SEARCH,)), DONE),
    )

    assert 'event: step\ndata: {"tool": "search_documents", "description": "Searching: x"}' in text
    assert text.index("event: step") < text.index("event: token")
    assert '"page_number": 7' in text
    assert len(completion.prompts) == 1
    assert embedder.queries == []


def test_agent_failure_falls_back_to_a_plain_search(monkeypatch: pytest.MonkeyPatch) -> None:
    text, embedder = _post(
        monkeypatch,
        {"question": "q?", "mode": "agent"},
        completion=_Completion(),
        tool_model=_ToolModel(error=RuntimeError("groq down")),
    )

    assert FALLBACK_STEP in text
    assert embedder.queries == ["q?"]
    assert '"page_number": 1' in text
    assert text.strip().endswith("event: done\ndata: {}")


def test_agent_mode_without_a_tool_provider_uses_the_simple_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text, embedder = _post(
        monkeypatch, {"question": "q?", "mode": "agent"}, completion=_Completion(), tool_model=None
    )

    assert "event: step" not in text
    assert embedder.queries == ["q?"]


def test_auto_mode_keeps_simple_questions_on_the_simple_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text, embedder = _post(
        monkeypatch,
        {"question": "What is GOVERN?", "mode": "auto"},
        completion=_Completion(plan="What is the GOVERN function?"),
        tool_model=_ToolModel(error=AssertionError("agent must not run")),
    )

    assert "event: step" not in text
    assert embedder.queries == ["What is GOVERN?"]


def test_auto_mode_uses_the_agent_for_split_questions(monkeypatch: pytest.MonkeyPatch) -> None:
    text, embedder = _post(
        monkeypatch,
        {"question": "A and B?", "mode": "auto"},
        completion=_Completion(plan="What is A?\nWhat is B?"),
        tool_model=_ToolModel(ToolCompletion(tool_calls=(SEARCH,)), DONE),
    )

    assert "event: step" in text
    assert embedder.queries == []


def test_simple_mode_never_asks_for_a_tool_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    def _forbidden(_settings: Any) -> Any:
        raise AssertionError("simple mode must not build a tool provider")

    embedder = _Embedder()
    monkeypatch.setattr(chat_route, "get_embedding_provider", lambda _s: embedder)
    monkeypatch.setattr(chat_route, "get_completion_provider", lambda _s: _Completion())
    monkeypatch.setattr(chat_route, "get_tool_calling_provider", _forbidden)

    async def _retrieve(*_a: Any, **_k: Any) -> list[RetrievedChunk]:
        return [_chunk(1)]

    monkeypatch.setattr(chat_route, "retrieve_chunks", _retrieve)
    response = TestClient(_app()).post("/api/v1/chat", json={"question": "q?"})

    assert response.status_code == 200
    assert "event: step" not in response.text


async def test_failed_fallback_search_ends_the_stream_with_an_error() -> None:
    async def _broken_search() -> list[RetrievedChunk]:
        raise RuntimeError("embeddings down")

    events = [
        event
        async for event in stream_agent_chat(
            tool_provider=_ToolModel(error=RuntimeError("groq down")),
            completion_provider=_Completion(),
            toolbox=_Toolbox(),
            question="q?",
            history=[],
            fallback_search=_broken_search,
            max_rounds=4,
            token_budget=4000,
            max_evidence=6,
        )
    ]

    assert events[-2].startswith("event: error")
    assert events[-1] == "event: done\ndata: {}\n\n"
