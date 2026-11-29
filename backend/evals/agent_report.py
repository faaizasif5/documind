"""Cost and evidence numbers for the items an answers run sent through the agent."""

import statistics
from collections import Counter
from collections.abc import Sequence

from evals.runner import AnswerRecord
from evals.schema import GoldenItem


def summarize_agent_runs(
    records: Sequence[AnswerRecord], items: Sequence[GoldenItem]
) -> dict[str, object]:
    """Per-item means/medians over agent items, plus how often evidence covered every page."""
    expected = {item.question: set(item.evidence_pages) for item in items}
    runs = [(record, record.agent) for record in records if record.agent is not None]
    if not runs:
        return {"items": 0}
    stats = [run for _, run in runs]
    recalls = []
    for record, _ in runs:
        pages = expected.get(record.question) or set()
        if pages:
            found = {tuple(page) for page in record.retrieved}
            recalls.append(len(found & pages) / len(pages))
    return {
        "items": len(stats),
        "mean_rounds": round(statistics.mean(s.rounds for s in stats), 2),
        "mean_tool_calls": round(statistics.mean(s.tool_calls for s in stats), 2),
        "mean_tokens": round(statistics.mean(s.prompt_tokens + s.completion_tokens for s in stats)),
        "max_tokens": max(s.prompt_tokens + s.completion_tokens for s in stats),
        "median_model_seconds": round(statistics.median(s.model_seconds for s in stats), 2),
        "stop_reasons": dict(Counter(s.stop_reason for s in stats)),
        "evidence_recall": round(statistics.mean(recalls), 3) if recalls else None,
    }


def render_agent_summary(summary: dict[str, object]) -> str:
    if not summary.get("items"):
        return "agent: no items used the agent"
    return (
        f"agent: {summary['items']} items · rounds {summary['mean_rounds']} · tool calls "
        f"{summary['mean_tool_calls']} · tokens {summary['mean_tokens']} (max "
        f"{summary['max_tokens']}) · model time median {summary['median_model_seconds']} s · "
        f"stops {summary['stop_reasons']} · evidence recall {summary['evidence_recall']}"
    )
