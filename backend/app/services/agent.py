"""Agent mode: let the model gather evidence with tools before the normal cited answer.

The loop only collects evidence. The answer itself still streams through
``rag.stream_chat_response``, so citations and the cited-sources filter work exactly as in
the simple path. Limits keep it inside Groq's free tier: a round cap, a token budget for the
whole loop, a cap on calls per round, and a cap on evidence passed to the answer.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol

from app.services.agent_tools import ToolResult
from app.services.providers.base import AgentMessage, ToolCall, ToolCallingProvider, ToolSpec
from app.services.query_planning import TurnLike, format_history
from app.services.retrieval import RetrievedChunk, merge_round_robin

MAX_CALLS_PER_ROUND = 3

AGENT_SYSTEM_PROMPT = (
    "You research questions about the user's uploaded documents using the tools. Search for "
    "each distinct thing the question needs; read a page when an excerpt looks relevant but "
    "incomplete. Use document labels (D1, D2, ...) exactly as tools show them. Do not answer "
    "the question yourself: when you have enough evidence, or the documents clearly don't "
    "contain it, reply with the single word DONE."
)

StopReason = Literal["done", "max_rounds", "token_budget"]


class Toolbox(Protocol):
    """What the loop needs from ``AgentToolbox``."""

    @property
    def specs(self) -> Sequence[ToolSpec]: ...

    async def run(self, call: ToolCall) -> ToolResult: ...


@dataclass(frozen=True, slots=True)
class AgentStep:
    """One tool call, described for the user (e.g. "Searching: CSF 2.0 profiles")."""

    tool: str
    description: str


@dataclass(slots=True)
class AgentResult:
    evidence: list[RetrievedChunk]
    steps: list[AgentStep] = field(default_factory=list)
    rounds: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    stop_reason: StopReason = "done"

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


def describe_call(call: ToolCall) -> str:
    arguments = call.arguments or {}
    if call.name == "search_documents":
        scope = f" in {arguments['document']}" if arguments.get("document") else ""
        return f"Searching{scope}: {arguments.get('query', '')}".strip()
    if call.name == "read_page":
        return f"Reading {arguments.get('document', '?')} page {arguments.get('page', '?')}"
    if call.name == "list_documents":
        return "Listing documents"
    return f"Calling {call.name}"


def build_agent_question(question: str, history: Sequence[TurnLike]) -> str:
    conversation = f"Conversation so far:\n{format_history(history)}\n\n" if history else ""
    return f"{conversation}Question: {question}"


def _estimated_tokens(text: str) -> int:
    return len(text) // 4 + 1


async def gather_evidence(
    provider: ToolCallingProvider,
    toolbox: Toolbox,
    question: str,
    history: Sequence[TurnLike] = (),
    *,
    max_rounds: int,
    token_budget: int,
    max_evidence: int,
) -> AgentResult:
    """Run the tool loop and return the evidence for the answer.

    Provider errors propagate, so the caller can fall back to the simple path.
    """
    messages = [
        AgentMessage(role="system", content=AGENT_SYSTEM_PROMPT),
        AgentMessage(role="user", content=build_agent_question(question, history)),
    ]
    found: list[list[RetrievedChunk]] = []
    result = AgentResult(evidence=[])

    while True:
        completion = await provider.complete_with_tools(messages, toolbox.specs)
        result.rounds += 1
        result.prompt_tokens += completion.prompt_tokens or 0
        result.completion_tokens += completion.completion_tokens or 0
        if not completion.tool_calls:
            result.stop_reason = "done"
            break

        messages.append(AgentMessage(role="assistant", tool_calls=completion.tool_calls))
        new_text = ""
        for index, call in enumerate(completion.tool_calls):
            # The API expects a reply to every call id, so extra calls get an error reply.
            if index >= MAX_CALLS_PER_ROUND:
                content = f"Error: at most {MAX_CALLS_PER_ROUND} tool calls per turn."
            else:
                tool_result = await toolbox.run(call)
                found.append(tool_result.chunks)
                result.steps.append(AgentStep(call.name, describe_call(call)))
                content = tool_result.content
            new_text += content
            messages.append(AgentMessage(role="tool", content=content, tool_call_id=call.id))

        if result.rounds == max_rounds:
            result.stop_reason = "max_rounds"
            break
        # Every round re-sends the whole conversation, so the next prompt is this one plus
        # the new tool output. Checking before the call keeps the loop under budget instead
        # of discovering the overshoot afterwards.
        next_prompt = (
            (completion.prompt_tokens or 0)
            + (completion.completion_tokens or 0)
            + _estimated_tokens(new_text)
        )
        if result.total_tokens + next_prompt > token_budget:
            result.stop_reason = "token_budget"
            break

    # Round-robin over tool calls, so one broad search can't crowd out pages read on purpose.
    result.evidence = merge_round_robin([chunks for chunks in found if chunks], max_evidence)
    return result
