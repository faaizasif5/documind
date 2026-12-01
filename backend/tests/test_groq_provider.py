"""GroqCompletionProvider with a fake OpenAI-compatible client (no API calls)."""

from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import httpx
import openai
import pytest

from app.core.config import Settings
from app.core.exceptions import CompletionTruncatedError, ProviderRateLimitError
from app.services.providers.base import TokenUsage
from app.services.providers.groq_provider import GroqCompletionProvider


def _settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "database_url": "postgresql+asyncpg://u:p@localhost:5432/db",
        "groq_api_key": "test-groq-key",
        "groq_completion_model": "test/model",
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


def _chunk(content: str | None, finish: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        choices=[SimpleNamespace(delta=SimpleNamespace(content=content), finish_reason=finish)],
        usage=None,
    )


def _usage_chunk(prompt: int, completion: int) -> SimpleNamespace:
    usage = SimpleNamespace(prompt_tokens=prompt, completion_tokens=completion)
    return SimpleNamespace(choices=[], usage=usage)


class _Completions:
    def __init__(self, chunks: list[SimpleNamespace], error: Exception | None = None) -> None:
        self._chunks = chunks
        self._error = error
        self.calls: list[dict[str, Any]] = []

    async def create(self, **kwargs: Any) -> AsyncIterator[SimpleNamespace]:
        self.calls.append(kwargs)
        if self._error is not None:
            raise self._error

        async def stream() -> AsyncIterator[SimpleNamespace]:
            for chunk in self._chunks:
                yield chunk

        return stream()


def _provider(completions: _Completions, **overrides: object) -> GroqCompletionProvider:
    provider = GroqCompletionProvider(_settings(**overrides))
    provider._client = SimpleNamespace(chat=SimpleNamespace(completions=completions))  # type: ignore[assignment]
    return provider


def _rate_limit_error(message: str, retry_after: str | None) -> openai.RateLimitError:
    headers = {"retry-after": retry_after} if retry_after else {}
    # openai>=3 types this as httpx2.Response; both accept an httpx.Response at runtime.
    response: Any = httpx.Response(429, headers=headers, request=httpx.Request("POST", "https://x"))
    return openai.RateLimitError(message, response=response, body=None)


async def _collect(provider: GroqCompletionProvider) -> str:
    return "".join([delta async for delta in provider.stream_completion("sys", "user")])


async def test_streams_text_and_skips_empty_chunks() -> None:
    completions = _Completions(
        [_chunk("Alpha "), _chunk(None), _usage_chunk(7, 2), _chunk("[Source 1].")]
    )

    text = await _collect(_provider(completions))

    assert text == "Alpha [Source 1]."
    call = completions.calls[0]
    assert call["model"] == "test/model"
    assert call["stream"] is True
    assert call["messages"] == [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "user"},
    ]


async def test_reasoning_format_is_sent_when_configured() -> None:
    hidden = _Completions([_chunk("x")])
    await _collect(_provider(hidden, groq_reasoning_format="hidden"))
    assert hidden.calls[0]["extra_body"] == {"reasoning_format": "hidden"}

    unset = _Completions([_chunk("x")])
    await _collect(_provider(unset, groq_reasoning_format=None))
    assert unset.calls[0]["extra_body"] is None


async def test_per_minute_429_carries_retry_hint() -> None:
    error = _rate_limit_error("Rate limit reached ... on tokens per minute (TPM)", "7")

    with pytest.raises(ProviderRateLimitError) as caught:
        await _collect(_provider(_Completions([], error)))

    assert caught.value.retry_after_seconds == pytest.approx(7.0)
    assert caught.value.daily_quota is False


async def test_daily_429_is_flagged_as_daily_quota() -> None:
    error = _rate_limit_error("Rate limit reached ... on requests per day (RPD)", None)

    with pytest.raises(ProviderRateLimitError) as caught:
        await _collect(_provider(_Completions([], error)))

    assert caught.value.daily_quota is True
    assert caught.value.retry_after_seconds is None


def test_sdk_retries_are_disabled_and_calls_time_out() -> None:
    provider = GroqCompletionProvider(_settings(ai_call_timeout_seconds=12))
    assert provider._client.max_retries == 0
    assert provider._client.timeout == 12


async def test_output_is_capped_and_truncation_is_raised_after_the_text() -> None:
    completions = _Completions([_chunk("partial "), _chunk("text", finish="length")])
    received: list[str] = []

    with pytest.raises(CompletionTruncatedError):
        async for delta in _provider(completions, groq_max_output_tokens=300).stream_completion(
            "sys", "user"
        ):
            received.append(delta)

    assert received == ["partial ", "text"]
    assert completions.calls[0]["max_completion_tokens"] == 300


async def test_stream_with_usage_reports_tokens_even_when_cut_short() -> None:
    completions = _Completions([_chunk("text", finish="length"), _usage_chunk(100, 300)])
    items: list[str | TokenUsage] = []

    with pytest.raises(CompletionTruncatedError):
        async for item in _provider(completions).stream_with_usage("sys", "user"):
            items.append(item)

    assert items == ["text", TokenUsage(100, 300)]
    assert completions.calls[0]["stream_options"] == {"include_usage": True}


async def test_usage_repeated_by_groq_is_reported_once() -> None:
    completions = _Completions([_chunk("x"), _usage_chunk(25, 2), _usage_chunk(25, 2)])

    items = [item async for item in _provider(completions).stream_with_usage("sys", "user")]

    assert items == ["x", TokenUsage(25, 2)]


async def test_a_normal_finish_is_not_truncation() -> None:
    assert await _collect(_provider(_Completions([_chunk("x", finish="stop")]))) == "x"


def test_default_output_cap_fits_groqs_output_tokens_per_minute() -> None:
    # Groq rejects a request whose expected output, bounded by the cap, exceeds 1,000.
    assert Settings.model_fields["groq_max_output_tokens"].default < 1_000
