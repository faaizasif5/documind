"""Answers eval in agent/auto mode: routing, throttling, caching, report (no API calls)."""

import uuid
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import pytest

from app.core.config import get_settings
from app.core.exceptions import ProviderRateLimitError
from app.services.providers.base import AgentMessage, ToolCompletion, ToolSpec
from app.services.rate_limiter import SlidingWindowRateLimiter
from app.services.retrieval import RetrievedChunk
from evals.agent_report import render_agent_summary, summarize_agent_runs
from evals.agent_runs import (
    AgentRun,
    AgentStats,
    CachedAgent,
    ThrottledToolProvider,
    agent_cache_key,
)
from evals.embedding_cache import CacheMissError
from evals.generation import TextCache
from evals.judge import JudgeVerdict
from evals.runner import run_answers
from evals.schema import Evidence, GoldenItem, Turn
from evals.throttle import describe_limit

DOC = uuid.uuid4()


def _chunk(page: int) -> RetrievedChunk:
    return RetrievedChunk(
        document_id=DOC, filename="a.pdf", page_number=page, chunk_index=page, content="text"
    )


def _stats(**overrides: Any) -> AgentStats:
    base: dict[str, Any] = {
        "rounds": 2,
        "tool_calls": 3,
        "prompt_tokens": 2000,
        "completion_tokens": 100,
        "stop_reason": "done",
        "model_seconds": 1.5,
        "steps": ["Searching: x"],
    }
    base.update(overrides)
    return AgentStats(**base)


def _item(item_id: str, question: str, pages: Sequence[int] = (1, 2)) -> GoldenItem:
    return GoldenItem(
        id=item_id,
        question=question,
        tag="multi_hop",
        evidence=[Evidence(filename="a.pdf", page=page) for page in pages],
        reference_answer="ref",
    )


class _Completion:
    async def stream_completion(self, system_prompt: str, user_prompt: str) -> AsyncIterator[str]:
        yield "Answer [Source 1]."


class _Judge:
    async def evaluate(self, **_kwargs: Any) -> JudgeVerdict:
        return JudgeVerdict(refused=False, faithfulness=5, correctness=4)


class _Agent:
    def __init__(self) -> None:
        self.questions: list[str] = []

    async def __call__(self, question: str, history: Sequence[Turn]) -> AgentRun:
        self.questions.append(question)
        return AgentRun([_chunk(1), _chunk(2)], _stats())


async def _answers(
    tmp_path: Path, items: list[GoldenItem], *, mode: str, planner: Any, agent: Any
) -> list[Any]:
    return await run_answers(
        None,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        _Completion(),
        _Judge(),  # type: ignore[arg-type]
        items,
        SlidingWindowRateLimiter(100, 10**9),
        TextCache(tmp_path / "answers.jsonl"),
        generation_model="groq:m",
        top_k=5,
        max_attempts=1,
        planner=planner,
        mode=mode,  # type: ignore[arg-type]
        agent=agent,
    )


async def test_auto_mode_sends_only_split_questions_to_the_agent(tmp_path: Path) -> None:
    async def planner(question: str, history: Sequence[Turn]) -> list[str]:
        return ["A?", "B?"]

    agent = _Agent()

    records = await _answers(
        tmp_path, [_item("mh-01", "A and B?")], mode="auto", planner=planner, agent=agent
    )

    assert agent.questions == ["A and B?"]
    assert records[0].agent == _stats()
    assert records[0].retrieved == [("a.pdf", 1), ("a.pdf", 2)]


async def test_agent_mode_skips_the_planner(tmp_path: Path) -> None:
    async def planner(question: str, history: Sequence[Turn]) -> list[str]:
        raise AssertionError("agent mode must not plan")

    agent = _Agent()

    await _answers(tmp_path, [_item("mh-01", "Q?")], mode="agent", planner=planner, agent=agent)

    assert agent.questions == ["Q?"]


async def test_agent_modes_need_an_agent_runner(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        await _answers(tmp_path, [], mode="auto", planner=None, agent=None)


class _FlakyTools:
    def __init__(self) -> None:
        self.calls = 0

    async def complete_with_tools(
        self, messages: Sequence[AgentMessage], tools: Sequence[ToolSpec]
    ) -> ToolCompletion:
        self.calls += 1
        if self.calls == 1:
            raise ProviderRateLimitError("tpm", retry_after_seconds=0.0, daily_quota=False)
        return ToolCompletion(text="DONE")


async def test_throttled_tools_retry_a_rate_limit_and_time_the_calls() -> None:
    inner = _FlakyTools()
    provider = ThrottledToolProvider(inner, SlidingWindowRateLimiter(100, 10**9), max_attempts=3)

    result = await provider.complete_with_tools([], [])

    assert result.text == "DONE"
    assert inner.calls == 2
    assert provider.active_seconds >= 0


async def test_offline_agent_miss_raises(tmp_path: Path) -> None:
    agent = CachedAgent(
        None,
        TextCache(tmp_path / "agent.jsonl"),
        None,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        get_settings(),
        model="groq:m",
        user_id=uuid.uuid4(),
    )

    with pytest.raises(CacheMissError):
        await agent("Q?", [])


def test_cache_key_changes_with_limits_and_question() -> None:
    settings = get_settings()
    tighter = settings.model_copy(update={"agent_token_budget": 1000})

    base = agent_cache_key("groq:m", settings, "Q?", "")

    assert base == agent_cache_key("groq:m", settings, "Q?", "")
    assert base != agent_cache_key("groq:m", tighter, "Q?", "")
    assert base != agent_cache_key("groq:m", settings, "Other?", "")


async def test_report_summarizes_cost_and_evidence(tmp_path: Path) -> None:
    async def planner(question: str, history: Sequence[Turn]) -> list[str]:
        return ["A?", "B?"]

    items = [_item("mh-01", "Q1?", pages=(1, 2)), _item("mh-02", "Q2?", pages=(1, 9))]
    records = await _answers(tmp_path, items, mode="auto", planner=planner, agent=_Agent())

    summary = summarize_agent_runs(records, items)

    assert summary["items"] == 2
    assert summary["mean_tokens"] == 2100
    assert summary["stop_reasons"] == {"done": 2}
    assert summary["evidence_recall"] == 0.75
    assert "evidence recall 0.75" in render_agent_summary(summary)
    assert render_agent_summary({"items": 0}) == "agent: no items used the agent"


def test_describe_limit_names_the_window_and_hides_the_org() -> None:
    groq = (
        "Error code: 429 - Rate limit reached for model `qwen/qwen3.8-27b` in organization "
        "`org_secret` service tier `on_demand` on tokens per day (TPD): Limit 500000, "
        "Used 499100, Requested 1500. Please try again in 2m."
    )
    wrapped = ProviderRateLimitError("Groq chat rate limited", daily_quota=True)
    wrapped.__cause__ = RuntimeError(groq)

    described = describe_limit(wrapped)

    assert described == (
        "qwen/qwen3.8-27b tokens per day (TPD): used 499100 of 500000, this request needed 1500"
    )
    assert "org_secret" not in described
    assert describe_limit(RuntimeError("boom")) is None
