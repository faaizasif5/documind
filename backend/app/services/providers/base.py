from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol, runtime_checkable


@runtime_checkable
class EmbeddingProvider(Protocol):
    """Provider-agnostic embedding interface.

    Implementations must return vectors of length ``settings.embedding_dim``.
    Document and query embeddings are separated because some providers (Gemini)
    accept a task type that improves retrieval quality.
    """

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """Embed a batch of document chunks."""
        ...

    async def embed_query(self, text: str) -> list[float]:
        """Embed a single search query."""
        ...


@runtime_checkable
class CompletionProvider(Protocol):
    """Provider-agnostic streaming completion interface.

    Yields plain text deltas so callers don't depend on a provider's chunk shape.
    """

    def stream_completion(self, system_prompt: str, user_prompt: str) -> AsyncIterator[str]:
        """Stream the model's answer as incremental text fragments."""
        ...


@dataclass(frozen=True, slots=True)
class TokenUsage:
    """Tokens one model call used, as the provider counted them."""

    prompt_tokens: int
    completion_tokens: int


@runtime_checkable
class UsageReportingProvider(Protocol):
    """A completion provider that also reports token usage for a streamed answer.

    Separate from ``CompletionProvider`` because not every provider can.
    """

    def stream_with_usage(
        self, system_prompt: str, user_prompt: str
    ) -> AsyncIterator[str | TokenUsage]:
        """Like ``stream_completion``, plus one ``TokenUsage`` near the end if available."""
        ...


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """A tool the model may call; ``parameters`` is a JSON Schema object."""

    name: str
    description: str
    parameters: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class ToolCall:
    """One tool call requested by the model.

    ``arguments`` is ``None`` when the model's JSON didn't parse; ``raw_arguments`` keeps the
    original text so the call can be echoed back to the provider unchanged.
    """

    id: str
    name: str
    arguments: dict[str, Any] | None
    raw_arguments: str


@dataclass(frozen=True, slots=True)
class AgentMessage:
    """A provider-agnostic chat message for tool-calling conversations."""

    role: Literal["system", "user", "assistant", "tool"]
    content: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str | None = None


@dataclass(frozen=True, slots=True)
class ToolCompletion:
    """The model's reply: final text, or tool calls to run before asking again."""

    text: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    prompt_tokens: int | None = None
    completion_tokens: int | None = None


@runtime_checkable
class ToolCallingProvider(Protocol):
    """Non-streaming completion that may return tool calls instead of text.

    Separate from ``CompletionProvider`` because not every chat provider supports tools
    (the factory returns ``None`` for those, and agent mode falls back to the simple path).
    """

    async def complete_with_tools(
        self, messages: Sequence[AgentMessage], tools: Sequence[ToolSpec]
    ) -> ToolCompletion:
        """One model turn over ``messages`` with ``tools`` available."""
        ...
