from typing import Any

import pytest

from app.core.config import Settings
from app.services.providers.factory import (
    get_completion_provider,
    get_embedding_provider,
    get_tool_calling_provider,
    warm_up_providers,
)
from app.services.providers.gemini_provider import (
    GeminiCompletionProvider,
    GeminiEmbeddingProvider,
)
from app.services.providers.groq_provider import GroqCompletionProvider
from app.services.providers.rate_limited import RateLimitedEmbeddingProvider


def _settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "database_url": "postgresql+asyncpg://u:p@localhost:5432/db",
        "gemini_api_key": "test-gemini-key",
        "groq_api_key": "test-groq-key",
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


def test_embeddings_always_use_gemini() -> None:
    provider = get_embedding_provider(_settings(completion_provider="groq"))
    assert isinstance(provider, RateLimitedEmbeddingProvider)
    assert isinstance(provider.inner, GeminiEmbeddingProvider)


def test_gemini_embeddings_require_key() -> None:
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        get_embedding_provider(_settings(gemini_api_key=None))


def test_chat_defaults_to_groq() -> None:
    assert isinstance(get_completion_provider(_settings()), GroqCompletionProvider)


def test_chat_can_use_gemini() -> None:
    provider = get_completion_provider(_settings(completion_provider="gemini"))
    assert isinstance(provider, GeminiCompletionProvider)


def test_groq_chat_requires_key() -> None:
    with pytest.raises(ValueError, match="GROQ_API_KEY"):
        get_completion_provider(_settings(groq_api_key=None))


def test_openai_is_no_longer_a_provider() -> None:
    with pytest.raises(ValueError):
        _settings(completion_provider="openai")


def test_providers_share_one_process_wide_limiter() -> None:
    first = get_embedding_provider(_settings())
    second = get_embedding_provider(_settings())
    assert first._limiter is second._limiter


def test_clients_are_built_once() -> None:
    chat = get_completion_provider(_settings())

    assert get_completion_provider(_settings()) is chat
    tools: object = get_tool_calling_provider(_settings())
    assert tools is chat
    assert get_embedding_provider(_settings()).inner is get_embedding_provider(_settings()).inner
    gemini = _settings(completion_provider="gemini")
    assert get_completion_provider(gemini) is get_completion_provider(gemini)


def test_changed_settings_get_their_own_client() -> None:
    first = get_completion_provider(_settings())

    assert get_completion_provider(_settings(groq_api_key="another-key")) is not first


def test_a_missing_key_is_reported_every_time() -> None:
    for _ in range(2):
        with pytest.raises(ValueError, match="GROQ_API_KEY"):
            get_completion_provider(_settings(groq_api_key=None))


def test_warm_up_builds_the_clients_requests_will_use(monkeypatch: pytest.MonkeyPatch) -> None:
    built: list[str] = []
    for client in (GroqCompletionProvider, GeminiEmbeddingProvider):
        original = client.__init__

        def counted(
            self: Any, settings: Settings, *, _name: str = client.__name__, _init: Any = original
        ) -> None:
            built.append(_name)
            _init(self, settings)

        monkeypatch.setattr(client, "__init__", counted)
    settings = _settings(groq_api_key="warm-up-key", gemini_api_key="warm-up-key")

    warm_up_providers(settings)
    get_completion_provider(settings)
    get_tool_calling_provider(settings)
    get_embedding_provider(settings)

    assert sorted(built) == ["GeminiEmbeddingProvider", "GroqCompletionProvider"]


def test_warm_up_without_keys_does_not_stop_the_app(caplog: pytest.LogCaptureFixture) -> None:
    warm_up_providers(_settings(groq_api_key=None, gemini_api_key=None))

    assert caplog.text.count("ValueError") == 2


def test_batch_size_must_fit_ingestion_budget() -> None:
    with pytest.raises(ValueError, match="EMBEDDING_BATCH_SIZE"):
        _settings(embedding_rpm=100, embedding_query_reserve_rpm=10, embedding_batch_size=91)
