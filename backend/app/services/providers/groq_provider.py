import json
from collections.abc import AsyncIterator, Sequence
from typing import Any, cast

import openai
from openai import AsyncOpenAI
from openai.types.chat import ChatCompletion

from app.core.config import Settings
from app.core.exceptions import (
    CompletionTruncatedError,
    ProviderError,
    ProviderRateLimitError,
)
from app.services.providers.base import (
    AgentMessage,
    TokenUsage,
    ToolCall,
    ToolCompletion,
    ToolSpec,
)

# Groq names the exhausted window in its 429 message, e.g.
# "... on requests per day (RPD): Limit 1000, Used 1000 ..." or "... tokens per minute (TPM) ...".
_DAILY_MARKERS = ("per day", "(RPD)", "(TPD)")


def retry_after_seconds(exc: openai.RateLimitError) -> float | None:
    header = exc.response.headers.get("retry-after")
    try:
        return float(header) if header is not None else None
    except ValueError:
        return None


def is_daily_limit(exc: openai.RateLimitError) -> bool:
    message = str(exc)
    return any(marker in message for marker in _DAILY_MARKERS)


class GroqCompletionProvider:
    """CompletionProvider backed by Groq's OpenAI-compatible chat API (streaming).

    One attempt per call, like the Gemini providers: the SDK's own retries are off and a
    429 becomes ``ProviderRateLimitError`` with Groq's retry hint, so callers decide
    whether and when to retry.
    """

    def __init__(self, settings: Settings) -> None:
        if not settings.groq_api_key:
            raise ValueError("GROQ_API_KEY is required when COMPLETION_PROVIDER=groq")
        self._client = AsyncOpenAI(
            api_key=settings.groq_api_key,
            base_url=settings.groq_base_url,
            max_retries=0,
            timeout=settings.ai_call_timeout_seconds,
        )
        self._model = settings.groq_completion_model
        self._max_output_tokens = settings.groq_max_output_tokens
        self._extra_body: dict[str, Any] = (
            {"reasoning_format": settings.groq_reasoning_format}
            if settings.groq_reasoning_format
            else {}
        )

    async def stream_completion(self, system_prompt: str, user_prompt: str) -> AsyncIterator[str]:
        async for item in self.stream_with_usage(system_prompt, user_prompt):
            if isinstance(item, str):
                yield item

    async def stream_with_usage(
        self, system_prompt: str, user_prompt: str
    ) -> AsyncIterator[str | TokenUsage]:
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        try:
            stream = await self._client.chat.completions.create(
                model=self._model,
                messages=cast(Any, messages),
                stream=True,
                stream_options={"include_usage": True},
                max_completion_tokens=self._max_output_tokens,
                extra_body=self._extra_body or None,
            )
        except openai.RateLimitError as exc:
            raise ProviderRateLimitError(
                f"Groq chat rate limited ({self._model})",
                retry_after_seconds=retry_after_seconds(exc),
                daily_quota=is_daily_limit(exc),
            ) from exc
        truncated = False
        usage: TokenUsage | None = None
        async for chunk in stream:
            # Groq repeats the same totals on two chunks, so report them once, at the end.
            if chunk.usage is not None:
                usage = TokenUsage(chunk.usage.prompt_tokens, chunk.usage.completion_tokens)
            if not chunk.choices:
                continue
            choice = chunk.choices[0]
            truncated = truncated or choice.finish_reason == "length"
            if choice.delta.content:
                yield choice.delta.content
        if usage is not None:
            yield usage
        if truncated:
            raise CompletionTruncatedError

    async def complete_with_tools(
        self, messages: Sequence[AgentMessage], tools: Sequence[ToolSpec]
    ) -> ToolCompletion:
        try:
            response = await self._client.chat.completions.create(
                model=self._model,
                messages=cast(Any, to_openai_messages(messages)),
                tools=cast(Any, to_openai_tools(tools)),
                tool_choice="auto",
                max_completion_tokens=self._max_output_tokens,
                extra_body=self._extra_body or None,
            )
        except openai.RateLimitError as exc:
            raise ProviderRateLimitError(
                f"Groq chat rate limited ({self._model})",
                retry_after_seconds=retry_after_seconds(exc),
                daily_quota=is_daily_limit(exc),
            ) from exc
        except openai.APIError as exc:
            # Includes Groq's 400 "tool_use_failed" when the model emits a malformed call.
            raise ProviderError(f"Groq tool call failed ({self._model})") from exc
        return parse_tool_completion(response)


def to_openai_messages(messages: Sequence[AgentMessage]) -> list[dict[str, Any]]:
    converted: list[dict[str, Any]] = []
    for message in messages:
        item: dict[str, Any] = {"role": message.role, "content": message.content}
        if message.tool_calls:
            item["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {"name": call.name, "arguments": call.raw_arguments},
                }
                for call in message.tool_calls
            ]
        if message.tool_call_id is not None:
            item["tool_call_id"] = message.tool_call_id
        converted.append(item)
    return converted


def to_openai_tools(tools: Sequence[ToolSpec]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": dict(tool.parameters),
            },
        }
        for tool in tools
    ]


def _parse_arguments(raw: str) -> dict[str, Any] | None:
    try:
        parsed = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def parse_tool_completion(response: ChatCompletion) -> ToolCompletion:
    if not response.choices:
        raise ProviderError("Groq returned no choices")
    message = response.choices[0].message
    calls = tuple(
        ToolCall(
            id=call.id,
            name=call.function.name,
            arguments=_parse_arguments(call.function.arguments),
            raw_arguments=call.function.arguments,
        )
        for call in message.tool_calls or []
        if call.type == "function"
    )
    usage = response.usage
    return ToolCompletion(
        text=message.content or "",
        tool_calls=calls,
        prompt_tokens=usage.prompt_tokens if usage else None,
        completion_tokens=usage.completion_tokens if usage else None,
    )
