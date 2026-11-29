"""Time limits for a whole chat question (no API calls)."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from app.api.routes import chat as chat_route
from app.api.routes import search as search_route
from app.core.auth import CurrentUser, get_current_user, get_reader
from app.core.config import Settings, get_settings
from app.db.session import get_session_factory
from app.main import create_app
from app.services.deadline import Deadline, stream_until
from app.services.retrieval import RetrievedChunk
from tests.doubles import fake_sessions


async def _collect(events: AsyncIterator[str]) -> list[str]:
    return [event async for event in events]


async def test_events_pass_through_within_the_deadline() -> None:
    async def events() -> AsyncIterator[str]:
        yield "a"
        yield "b"

    assert await _collect(stream_until(events(), Deadline(5), on_timeout=("late",))) == ["a", "b"]


async def test_a_stuck_stream_is_stopped_and_cleaned_up() -> None:
    cleaned_up = False

    async def events() -> AsyncIterator[str]:
        nonlocal cleaned_up
        try:
            yield "a"
            await asyncio.sleep(60)
            yield "never"
        finally:
            cleaned_up = True

    result = await _collect(stream_until(events(), Deadline(0.05), on_timeout=("error", "done")))

    assert result == ["a", "error", "done"]
    assert cleaned_up


async def test_the_deadline_is_for_the_whole_stream_not_each_event() -> None:
    async def events() -> AsyncIterator[str]:
        for n in range(100):
            await asyncio.sleep(0.02)
            yield str(n)

    result = await _collect(stream_until(events(), Deadline(0.15), on_timeout=("late",)))

    assert result[-1] == "late"
    assert 1 <= len(result) < 20


async def test_other_errors_are_not_hidden() -> None:
    async def events() -> AsyncIterator[str]:
        yield "a"
        raise ValueError("bug")

    with pytest.raises(ValueError, match="bug"):
        await _collect(stream_until(events(), Deadline(5), on_timeout=("late",)))


class _Completion:
    def __init__(self, *, plan_delay: float = 0, answer_delay: float = 0) -> None:
        self._plan_delay = plan_delay
        self._answer_delay = answer_delay

    async def stream_completion(self, system_prompt: str, user_prompt: str) -> AsyncIterator[str]:
        if user_prompt.endswith("Search queries:"):
            await asyncio.sleep(self._plan_delay)
            yield "q"
            return
        yield "Partial"
        await asyncio.sleep(self._answer_delay)
        yield " answer"


class _Embedder:
    def __init__(self, delay: float = 0) -> None:
        self._delay = delay

    async def embed_query(self, text: str) -> list[float]:
        await asyncio.sleep(self._delay)
        return [0.1]


async def _ask(
    monkeypatch: pytest.MonkeyPatch, completion: _Completion, embedder: _Embedder
) -> httpx.Response:
    async def retrieve(*_a: Any, **_k: Any) -> list[RetrievedChunk]:
        return [
            RetrievedChunk(
                document_id=uuid.uuid4(),
                filename="a.pdf",
                page_number=1,
                chunk_index=0,
                content="text",
            )
        ]

    monkeypatch.setattr(chat_route, "get_embedding_provider", lambda _s: embedder)
    monkeypatch.setattr(chat_route, "get_completion_provider", lambda _s: completion)
    monkeypatch.setattr(chat_route, "retrieve_chunks", retrieve)
    return await _post("/chat", {"question": "q?"}, chat_deadline_seconds=0.2)


async def _post(path: str, body: dict[str, Any], **limits: float) -> httpx.Response:
    app = create_app()

    async def user() -> CurrentUser:
        return CurrentUser(id=uuid.uuid4())

    def settings() -> Settings:
        return get_settings().model_copy(update=limits)

    app.dependency_overrides[get_current_user] = user
    app.dependency_overrides[get_reader] = user
    app.dependency_overrides[get_session_factory] = fake_sessions()
    app.dependency_overrides[get_settings] = settings
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test/api/v1") as client:
        return await client.post(path, json=body)


async def test_slow_planning_is_a_502(monkeypatch: pytest.MonkeyPatch) -> None:
    response = await _ask(monkeypatch, _Completion(plan_delay=60), _Embedder())
    assert response.status_code == 502
    assert response.json()["error"]["message"] == chat_route.DEADLINE_MESSAGE


async def test_slow_embedding_is_a_502(monkeypatch: pytest.MonkeyPatch) -> None:
    response = await _ask(monkeypatch, _Completion(), _Embedder(delay=60))
    assert response.status_code == 502
    assert response.json()["error"]["message"] == chat_route.DEADLINE_MESSAGE


async def test_slow_answer_ends_with_an_in_band_error(monkeypatch: pytest.MonkeyPatch) -> None:
    response = await _ask(monkeypatch, _Completion(answer_delay=60), _Embedder())
    assert response.status_code == 200
    assert '"text": "Partial"' in response.text
    assert chat_route.DEADLINE_MESSAGE in response.text
    assert response.text.endswith("event: done\ndata: {}\n\n")


async def test_an_internal_timeout_is_not_mistaken_for_the_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def retrieve(*_a: Any, **_k: Any) -> list[RetrievedChunk]:
        raise TimeoutError("database")

    monkeypatch.setattr(chat_route, "get_embedding_provider", lambda _s: _Embedder())
    monkeypatch.setattr(chat_route, "get_completion_provider", lambda _s: _Completion())
    monkeypatch.setattr(chat_route, "retrieve_chunks", retrieve)
    with pytest.raises(TimeoutError, match="database"):
        await _post("/chat", {"question": "q?"})


async def test_slow_search_embedding_is_a_502(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(search_route, "get_embedding_provider", lambda _s: _Embedder(delay=60))
    response = await _post("/search", {"query": "q"}, ai_call_timeout_seconds=0.1)
    assert response.status_code == 502
