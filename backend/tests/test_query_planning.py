"""Query planning: prompt shape, parsing, the single-query rule, and the chat route's use of it."""

import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.routes import chat as chat_route
from app.core.auth import CurrentUser, get_current_user
from app.db.session import get_db_session
from app.main import create_app
from app.schemas.chat import ChatRequest, ChatTurn
from app.services.query_planning import (
    MAX_HISTORY_TURNS,
    MAX_QUERIES,
    MAX_TURN_CHARS,
    build_plan_prompt,
    format_history,
    parse_plan,
    plan_queries,
    retrieval_queries,
)
from app.services.retrieval import RetrievedChunk, merge_round_robin

HISTORY = [
    ChatTurn(role="user", content="What are the CSF 2.0 Functions?"),
    ChatTurn(role="assistant", content="GOVERN, IDENTIFY, PROTECT, DETECT, RESPOND, RECOVER."),
]


class _Planner:
    def __init__(self, reply: str = "", error: Exception | None = None) -> None:
        self._reply = reply
        self._error = error
        self.prompts: list[str] = []

    async def stream_completion(self, system_prompt: str, user_prompt: str) -> AsyncIterator[str]:
        self.prompts.append(user_prompt)
        if self._error is not None:
            raise self._error
        yield self._reply


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Which CSF 2.0 Function is central?", ["Which CSF 2.0 Function is central?"]),
        ('  "Which Function is central?"  ', ["Which Function is central?"]),
        ("Search queries: Which Function is central?", ["Which Function is central?"]),
        (
            "1. What does the AI RMF say?\n2) What does CSF 2.0 say?",
            [
                "What does the AI RMF say?",
                "What does CSF 2.0 say?",
            ],
        ),
        ("- A?\n* B?\n• C?\n- D?", ["A?", "B?", "C?"]),
        ("Same question?\nsame question?", ["Same question?"]),
        ("   \n  ", []),
    ],
)
def test_parse_plan(raw: str, expected: list[str]) -> None:
    assert parse_plan(raw) == expected


def test_parse_plan_caps_query_count() -> None:
    assert len(parse_plan("\n".join(f"Q{i}?" for i in range(10)))) == MAX_QUERIES


def test_format_history_keeps_last_turns_and_truncates() -> None:
    turns = [ChatTurn(role="user", content=f"q{i}") for i in range(10)]
    turns.append(ChatTurn(role="assistant", content="x" * (MAX_TURN_CHARS + 50)))

    lines = format_history(turns).splitlines()

    assert len(lines) == MAX_HISTORY_TURNS
    assert lines[0] == "User: q5"
    assert lines[-1].endswith(" …")


def test_plan_prompt_includes_conversation_only_when_present() -> None:
    with_history = build_plan_prompt("Which one is central?", HISTORY)
    without = build_plan_prompt("What is GOVERN?", [])

    assert "User: What are the CSF 2.0 Functions?" in with_history
    assert with_history.endswith("Question: Which one is central?\n\nSearch queries:")
    assert without == "Question: What is GOVERN?\n\nSearch queries:"


async def test_single_query_without_history_keeps_the_exact_question() -> None:
    provider = _Planner("What is the GOVERN function?")

    assert await plan_queries(provider, "What is GOVERN?", []) == ["What is GOVERN?"]


async def test_two_part_question_is_split() -> None:
    provider = _Planner("What does the AI RMF say about X?\nWhat does CSF 2.0 say about X?")

    queries = await plan_queries(provider, "What do the AI RMF and CSF 2.0 say about X?", [])

    assert queries == ["What does the AI RMF say about X?", "What does CSF 2.0 say about X?"]


async def test_follow_up_uses_the_resolved_query() -> None:
    provider = _Planner("Which CSF 2.0 Function is central?")

    queries = await plan_queries(provider, "Which one is central?", HISTORY)

    assert queries == ["Which CSF 2.0 Function is central?"]


async def test_empty_plan_falls_back_to_question() -> None:
    assert await plan_queries(_Planner("  "), "Which one?", HISTORY) == ["Which one?"]


def test_retrieval_queries_lead_with_the_question_only_for_split_first_messages() -> None:
    split = ["A?", "B?"]

    assert retrieval_queries("A and B?", [], split) == ["A and B?", "A?", "B?"]
    assert retrieval_queries("Those two?", HISTORY, split) == split
    assert retrieval_queries("A?", [], ["A?"]) == ["A?"]


def test_chat_request_caps_history_at_six_turns() -> None:
    turn = {"role": "user", "content": "hi"}
    ChatRequest.model_validate({"question": "q", "history": [turn] * 6})
    with pytest.raises(ValidationError):
        ChatRequest.model_validate({"question": "q", "history": [turn] * 7})


def _chunk(document: uuid.UUID, index: int) -> RetrievedChunk:
    return RetrievedChunk(
        document_id=document, filename="a.pdf", page_number=index, chunk_index=index, content=""
    )


def test_round_robin_gives_each_query_a_share_and_skips_duplicates() -> None:
    a, b = uuid.uuid4(), uuid.uuid4()
    first = [_chunk(a, 1), _chunk(a, 2), _chunk(a, 3)]
    second = [_chunk(b, 1), _chunk(a, 1), _chunk(b, 2)]

    merged = merge_round_robin([first, second], top_k=4)

    assert [(c.document_id, c.chunk_index) for c in merged] == [(a, 1), (b, 1), (a, 2), (a, 3)]


def test_round_robin_with_one_list_is_unchanged() -> None:
    a = uuid.uuid4()
    only = [_chunk(a, i) for i in range(5)]
    assert merge_round_robin([only], top_k=3) == only[:3]


def _authenticated_app() -> FastAPI:
    app = create_app()

    async def _db() -> AsyncIterator[None]:
        yield None

    async def _user() -> CurrentUser:
        return CurrentUser(id=uuid.uuid4())

    app.dependency_overrides[get_db_session] = _db
    app.dependency_overrides[get_current_user] = _user
    return app


class _Embedder:
    def __init__(self) -> None:
        self.queries: list[str] = []

    async def embed_query(self, text: str) -> list[float]:
        self.queries.append(text)
        return [0.1]


def _post(
    monkeypatch: pytest.MonkeyPatch, completion: _Planner, history: list[ChatTurn]
) -> tuple[Any, _Embedder, int]:
    embedder = _Embedder()
    searches: list[list[float]] = []
    monkeypatch.setattr(chat_route, "get_embedding_provider", lambda _s: embedder)
    monkeypatch.setattr(chat_route, "get_completion_provider", lambda _s: completion)

    async def _retrieve(
        _session: Any, embedding: list[float], *_a: Any, **_k: Any
    ) -> list[RetrievedChunk]:
        searches.append(embedding)
        return []

    monkeypatch.setattr(chat_route, "retrieve_chunks", _retrieve)
    response = TestClient(_authenticated_app()).post(
        "/api/v1/chat",
        json={
            "question": "Which one is central?",
            "history": [turn.model_dump() for turn in history],
        },
    )
    return response, embedder, len(searches)


def test_chat_searches_once_per_planned_query(monkeypatch: pytest.MonkeyPatch) -> None:
    planner = _Planner("Which CSF 2.0 Function is central?\nWhy is GOVERN central?")

    response, embedder, searches = _post(monkeypatch, planner, HISTORY)

    assert response.status_code == 200
    assert embedder.queries == ["Which CSF 2.0 Function is central?", "Why is GOVERN central?"]
    assert searches == 2
    assert '"queries": ["Which CSF 2.0 Function is central?", "Why is GOVERN central?"]' in (
        response.text
    )


def test_split_first_message_also_searches_the_question_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    planner = _Planner("What does the AI RMF say?\nWhat does CSF 2.0 say?")

    response, embedder, searches = _post(monkeypatch, planner, [])

    assert embedder.queries == [
        "Which one is central?",
        "What does the AI RMF say?",
        "What does CSF 2.0 say?",
    ]
    assert searches == 3
    assert '"queries": ["What does the AI RMF say?", "What does CSF 2.0 say?"]' in response.text


def test_chat_falls_back_to_raw_question_when_planning_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response, embedder, searches = _post(monkeypatch, _Planner(error=RuntimeError("down")), HISTORY)

    assert response.status_code == 200
    assert embedder.queries == ["Which one is central?"]
    assert searches == 1
    assert "event: query" not in response.text
