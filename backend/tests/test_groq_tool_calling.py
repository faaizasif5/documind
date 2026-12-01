"""Groq tool calling: message/tool conversion, response parsing, errors (no API calls)."""

from types import SimpleNamespace
from typing import Any

import httpx
import openai
import pytest
from openai.types.chat import ChatCompletion

from app.core.config import Settings
from app.core.exceptions import ProviderError, ProviderRateLimitError
from app.services.providers.base import AgentMessage, ToolCall, ToolSpec
from app.services.providers.factory import get_tool_calling_provider
from app.services.providers.groq_provider import (
    GroqCompletionProvider,
    parse_tool_completion,
    to_openai_messages,
    to_openai_tools,
)

SEARCH = ToolSpec(
    name="search_documents",
    description="Search the user's documents.",
    parameters={"type": "object", "properties": {"query": {"type": "string"}}},
)


def _settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "database_url": "postgresql+asyncpg://u:p@localhost:5432/db",
        "groq_api_key": "test-groq-key",
        "groq_completion_model": "test/model",
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


def _completion(message: dict[str, Any], usage: dict[str, int] | None = None) -> ChatCompletion:
    return ChatCompletion.model_validate(
        {
            "id": "c1",
            "object": "chat.completion",
            "created": 0,
            "model": "test/model",
            "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
            "usage": usage,
        }
    )


def _call(arguments: str, call_id: str = "call_1") -> dict[str, Any]:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": "search_documents", "arguments": arguments},
    }


class _Completions:
    def __init__(self, result: ChatCompletion | None = None, error: Exception | None = None):
        self._result = result
        self._error = error
        self.calls: list[dict[str, Any]] = []

    async def create(self, **kwargs: Any) -> ChatCompletion:
        self.calls.append(kwargs)
        if self._error is not None:
            raise self._error
        assert self._result is not None
        return self._result


def _provider(completions: _Completions) -> GroqCompletionProvider:
    provider = GroqCompletionProvider(_settings())
    provider._client = SimpleNamespace(chat=SimpleNamespace(completions=completions))  # type: ignore[assignment]
    return provider


def _error_response(status: int) -> Any:
    return httpx.Response(status, request=httpx.Request("POST", "https://x"))


def test_messages_echo_tool_calls_and_results_in_openai_shape() -> None:
    call = ToolCall(id="call_1", name="search_documents", arguments=None, raw_arguments="{bad")

    converted = to_openai_messages(
        [
            AgentMessage(role="user", content="q?"),
            AgentMessage(role="assistant", tool_calls=(call,)),
            AgentMessage(role="tool", content="result", tool_call_id="call_1"),
        ]
    )

    assert converted[0] == {"role": "user", "content": "q?"}
    assert converted[1]["tool_calls"] == [
        {
            "id": "call_1",
            "type": "function",
            "function": {"name": "search_documents", "arguments": "{bad"},
        }
    ]
    assert converted[2] == {"role": "tool", "content": "result", "tool_call_id": "call_1"}


def test_tools_become_function_definitions() -> None:
    assert to_openai_tools([SEARCH]) == [
        {
            "type": "function",
            "function": {
                "name": "search_documents",
                "description": "Search the user's documents.",
                "parameters": {"type": "object", "properties": {"query": {"type": "string"}}},
            },
        }
    ]


def test_parse_reads_tool_calls_and_usage() -> None:
    response = _completion(
        {"role": "assistant", "content": None, "tool_calls": [_call('{"query": "CSF"}')]},
        usage={"prompt_tokens": 301, "completion_tokens": 38, "total_tokens": 339},
    )

    result = parse_tool_completion(response)

    assert result.text == ""
    assert result.tool_calls == (
        ToolCall(
            id="call_1",
            name="search_documents",
            arguments={"query": "CSF"},
            raw_arguments='{"query": "CSF"}',
        ),
    )
    assert (result.prompt_tokens, result.completion_tokens) == (301, 38)


@pytest.mark.parametrize(("raw", "expected"), [("{bad", None), ("[1]", None), ("", {})])
def test_unusable_arguments_are_kept_raw(raw: str, expected: dict[str, Any] | None) -> None:
    response = _completion({"role": "assistant", "content": None, "tool_calls": [_call(raw)]})

    call = parse_tool_completion(response).tool_calls[0]

    assert call.arguments == expected
    assert call.raw_arguments == raw


def test_parse_reads_final_text() -> None:
    result = parse_tool_completion(_completion({"role": "assistant", "content": "Done."}))

    assert result.text == "Done."
    assert result.tool_calls == ()


async def test_complete_with_tools_sends_tools_and_auto_choice() -> None:
    completions = _Completions(_completion({"role": "assistant", "content": "ok"}))

    result = await _provider(completions).complete_with_tools(
        [AgentMessage(role="user", content="q?")], [SEARCH]
    )

    assert result.text == "ok"
    sent = completions.calls[0]
    assert sent["tool_choice"] == "auto"
    assert sent["tools"][0]["function"]["name"] == "search_documents"
    assert "stream" not in sent


async def test_rate_limit_becomes_provider_rate_limit_error() -> None:
    error = openai.RateLimitError(
        "Rate limit reached on tokens per minute (TPM)", response=_error_response(429), body=None
    )

    with pytest.raises(ProviderRateLimitError) as raised:
        await _provider(_Completions(error=error)).complete_with_tools([], [SEARCH])

    assert raised.value.daily_quota is False


async def test_malformed_tool_call_becomes_provider_error() -> None:
    error = openai.BadRequestError(
        "tool_use_failed", response=_error_response(400), body={"code": "tool_use_failed"}
    )

    with pytest.raises(ProviderError):
        await _provider(_Completions(error=error)).complete_with_tools([], [SEARCH])


def test_factory_has_no_tool_provider_for_gemini() -> None:
    assert get_tool_calling_provider(_settings(completion_provider="gemini")) is None
    assert isinstance(get_tool_calling_provider(_settings()), GroqCompletionProvider)
