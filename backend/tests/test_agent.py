"""Agent loop with a scripted provider and a fake toolbox (no API calls, no database)."""

import uuid
from collections.abc import Sequence

import pytest

from app.schemas.chat import ChatTurn
from app.services.agent import (
    MAX_CALLS_PER_ROUND,
    build_agent_question,
    describe_call,
    gather_evidence,
)
from app.services.agent_tools import AGENT_TOOLS, ToolResult
from app.services.providers.base import AgentMessage, ToolCall, ToolCompletion, ToolSpec
from app.services.retrieval import RetrievedChunk

DOC = uuid.uuid4()


def _chunk(index: int) -> RetrievedChunk:
    return RetrievedChunk(
        document_id=DOC, filename="a.pdf", page_number=index, chunk_index=index, content=""
    )


def _call(name: str, call_id: str = "c1", **arguments: object) -> ToolCall:
    return ToolCall(id=call_id, name=name, arguments=dict(arguments), raw_arguments="{}")


def _turn(*calls: ToolCall, tokens: int = 100) -> ToolCompletion:
    return ToolCompletion(tool_calls=calls, prompt_tokens=tokens, completion_tokens=10)


DONE = ToolCompletion(text="DONE", prompt_tokens=100, completion_tokens=2)


class _Scripted:
    def __init__(self, *turns: ToolCompletion) -> None:
        self._turns = list(turns)
        self.seen: list[list[AgentMessage]] = []

    async def complete_with_tools(
        self, messages: Sequence[AgentMessage], tools: Sequence[ToolSpec]
    ) -> ToolCompletion:
        self.seen.append(list(messages))
        return self._turns.pop(0)


class _Toolbox:
    def __init__(self, chunks_per_call: dict[str, list[RetrievedChunk]] | None = None) -> None:
        self._chunks = chunks_per_call or {}
        self.calls: list[ToolCall] = []

    @property
    def specs(self) -> Sequence[ToolSpec]:
        return AGENT_TOOLS

    async def run(self, call: ToolCall) -> ToolResult:
        self.calls.append(call)
        return ToolResult(f"result {call.id}", self._chunks.get(call.id, []))


async def test_tool_results_go_back_to_the_model_and_evidence_is_kept() -> None:
    search = _call("search_documents", "s1", query="x")
    provider = _Scripted(_turn(search), DONE)
    toolbox = _Toolbox({"s1": [_chunk(1), _chunk(2)]})

    result = await gather_evidence(
        provider, toolbox, "q?", max_rounds=4, token_budget=10_000, max_evidence=6
    )

    assert result.stop_reason == "done"
    assert result.rounds == 2
    assert [chunk.chunk_index for chunk in result.evidence] == [1, 2]
    second_turn = provider.seen[1]
    assert second_turn[-2] == AgentMessage(role="assistant", tool_calls=(search,))
    assert second_turn[-1] == AgentMessage(role="tool", content="result s1", tool_call_id="s1")
    assert [step.description for step in result.steps] == ["Searching: x"]
    assert (result.prompt_tokens, result.completion_tokens) == (200, 12)


async def test_stops_at_the_round_cap() -> None:
    provider = _Scripted(*[_turn(_call("list_documents", f"c{i}")) for i in range(5)])

    result = await gather_evidence(
        provider, _Toolbox(), "q?", max_rounds=2, token_budget=10_000, max_evidence=6
    )

    assert result.stop_reason == "max_rounds"
    assert result.rounds == 2


async def test_stops_before_a_round_that_would_exceed_the_token_budget() -> None:
    provider = _Scripted(*[_turn(_call("list_documents", f"c{i}"), tokens=600) for i in range(5)])

    result = await gather_evidence(
        provider, _Toolbox(), "q?", max_rounds=10, token_budget=1_000, max_evidence=6
    )

    assert result.stop_reason == "token_budget"
    assert result.rounds == 1
    assert result.total_tokens == 610


async def test_budget_allows_rounds_that_fit() -> None:
    provider = _Scripted(_turn(_call("list_documents", "c1"), tokens=300), DONE)

    result = await gather_evidence(
        provider, _Toolbox(), "q?", max_rounds=10, token_budget=1_000, max_evidence=6
    )

    assert result.stop_reason == "done"
    assert result.rounds == 2


async def test_extra_calls_in_one_round_get_an_error_reply_not_a_run() -> None:
    calls = [_call("list_documents", f"c{i}") for i in range(MAX_CALLS_PER_ROUND + 1)]
    provider = _Scripted(_turn(*calls), DONE)
    toolbox = _Toolbox()

    await gather_evidence(
        provider, toolbox, "q?", max_rounds=4, token_budget=10_000, max_evidence=6
    )

    assert len(toolbox.calls) == MAX_CALLS_PER_ROUND
    replies = [m for m in provider.seen[1] if m.role == "tool"]
    assert len(replies) == len(calls)
    assert replies[-1].content.startswith("Error: at most")


async def test_a_broad_search_cannot_crowd_out_a_page_read_on_purpose() -> None:
    provider = _Scripted(
        _turn(_call("search_documents", "s1", query="a")),
        _turn(_call("read_page", "r1", document="D1", page=9)),
        DONE,
    )
    toolbox = _Toolbox({"s1": [_chunk(i) for i in range(1, 5)], "r1": [_chunk(9)]})

    result = await gather_evidence(
        provider, toolbox, "q?", max_rounds=4, token_budget=10_000, max_evidence=3
    )

    assert [chunk.chunk_index for chunk in result.evidence] == [1, 9, 2]


async def test_evidence_is_deduplicated_and_capped_round_robin() -> None:
    provider = _Scripted(
        _turn(_call("search_documents", "s1", query="a")),
        _turn(_call("read_page", "r1", document="D1", page=2)),
        DONE,
    )
    toolbox = _Toolbox({"s1": [_chunk(3), _chunk(2)], "r1": [_chunk(2), _chunk(5), _chunk(6)]})

    result = await gather_evidence(
        provider, toolbox, "q?", max_rounds=4, token_budget=10_000, max_evidence=3
    )

    assert [chunk.chunk_index for chunk in result.evidence] == [3, 2, 5]


async def test_provider_errors_propagate_for_the_callers_fallback() -> None:
    class _Down:
        async def complete_with_tools(
            self, messages: Sequence[AgentMessage], tools: Sequence[ToolSpec]
        ) -> ToolCompletion:
            raise RuntimeError("down")

    with pytest.raises(RuntimeError):
        await gather_evidence(
            _Down(), _Toolbox(), "q?", max_rounds=4, token_budget=10_000, max_evidence=6
        )


@pytest.mark.parametrize(
    ("call", "expected"),
    [
        (_call("search_documents", query="CSF profiles"), "Searching: CSF profiles"),
        (_call("search_documents", query="x", document="D2"), "Searching in D2: x"),
        (_call("read_page", document="D1", page=12), "Reading D1 page 12"),
        (_call("list_documents"), "Listing documents"),
    ],
)
def test_describe_call(call: ToolCall, expected: str) -> None:
    assert describe_call(call) == expected


def test_agent_question_includes_history_only_when_present() -> None:
    history = [ChatTurn(role="user", content="What is CSF?")]

    assert build_agent_question("Who wrote it?", []) == "Question: Who wrote it?"
    assert build_agent_question("Who wrote it?", history).startswith(
        "Conversation so far:\nUser: What is CSF?"
    )
