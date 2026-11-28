"""Turn the user's message into the search queries retrieval should run.

Retrieval embeds only the text it is given, so two kinds of question search badly as typed:
follow-ups ("Which one of those is in the middle?") lack the conversation, and two-part
questions ("What does the AI RMF say about X, and how does the Generative AI Profile...?")
collapse into one embedding that one half dominates. One short completion call fixes both: it
returns 1–3 standalone queries, one per distinct thing asked. The queries are for search only;
the answer prompt keeps the user's own words.
"""

import re
from collections.abc import Sequence
from typing import Protocol

from app.services.providers.base import CompletionProvider

MAX_HISTORY_TURNS = 6
MAX_TURN_CHARS = 600
MAX_QUERIES = 3
_MAX_QUERY_CHARS = 500
_LIST_MARKER = re.compile(r"^(?:[-*•]|\d+[.)])\s*")
_LABEL = re.compile(
    r"^(?:search queries|search query|standalone question|query|question)\s*\d*:\s*", re.I
)

PLAN_SYSTEM_PROMPT = (
    "You turn the user's latest question into search queries for a document search engine. "
    "Write each query as a standalone question: replace references such as 'it', 'those' or "
    "'the highest one' with what they refer to in the conversation, and keep the user's key "
    "terms. If the question asks about two or more distinct things (for example, what two "
    "different documents or frameworks say), write one query per thing, at most three. "
    "Otherwise write exactly one query; if the question already stands on its own, repeat it "
    "unchanged. Do not answer the question and do not add facts. Reply with the queries only, "
    "one per line, without numbering."
)


class TurnLike(Protocol):
    @property
    def role(self) -> str: ...

    @property
    def content(self) -> str: ...


def format_history(history: Sequence[TurnLike]) -> str:
    """The last few turns as "User: ..." / "Assistant: ..." lines, each one truncated."""
    lines = []
    for turn in history[-MAX_HISTORY_TURNS:]:
        speaker = "User" if turn.role == "user" else "Assistant"
        text = " ".join(turn.content.split())
        if len(text) > MAX_TURN_CHARS:
            text = text[:MAX_TURN_CHARS].rstrip() + " …"
        lines.append(f"{speaker}: {text}")
    return "\n".join(lines)


def build_plan_prompt(question: str, history: Sequence[TurnLike]) -> str:
    conversation = f"Conversation:\n{format_history(history)}\n\n" if history else ""
    return f"{conversation}Question: {question}\n\nSearch queries:"


def parse_plan(text: str) -> list[str]:
    """Queries from the model's reply, minus list markers, labels, quotes and duplicates."""
    queries: list[str] = []
    seen: set[str] = set()
    for raw_line in text.splitlines():
        line = _LABEL.sub("", _LIST_MARKER.sub("", raw_line.strip()))
        line = line.strip("\"'“”` ").strip()[:_MAX_QUERY_CHARS]
        if line and line.lower() not in seen:
            seen.add(line.lower())
            queries.append(line)
        if len(queries) == MAX_QUERIES:
            break
    return queries


def finalize_plan(question: str, history: Sequence[TurnLike], queries: list[str]) -> list[str]:
    # A single query for a first message adds nothing over the question itself, and keeping
    # the exact text keeps retrieval identical to the no-planning path for simple questions.
    if not queries or (len(queries) == 1 and not history):
        return [question]
    return queries


def retrieval_queries(
    question: str, history: Sequence[TurnLike], planned: Sequence[str]
) -> list[str]:
    """What to search, in merge order, for a plan of ``planned`` queries.

    A split first message also searches the whole question and takes its results first:
    measured offline, that restores first-hit ranking (MRR) while the sub-queries still give
    each part a share. A follow-up's own words are unresolved, so they are never searched.
    """
    if len(planned) < 2 or history:
        return list(planned)
    return [question, *planned]


async def plan_queries(
    provider: CompletionProvider, question: str, history: Sequence[TurnLike]
) -> list[str]:
    """Search queries for ``question``; provider errors propagate to the caller's fallback."""
    prompt = build_plan_prompt(question, history)
    text = "".join(
        [delta async for delta in provider.stream_completion(PLAN_SYSTEM_PROMPT, prompt)]
    )
    return finalize_plan(question, history, parse_plan(text))
