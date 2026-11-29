import logging
from functools import lru_cache

from app.core.config import Settings, get_settings
from app.services.providers.base import (
    CompletionProvider,
    EmbeddingProvider,
    ToolCallingProvider,
)
from app.services.providers.gemini_provider import (
    GeminiCompletionProvider,
    GeminiEmbeddingProvider,
)
from app.services.providers.groq_provider import GroqCompletionProvider
from app.services.providers.rate_limited import RateLimitedEmbeddingProvider
from app.services.rate_limiter import SlidingWindowRateLimiter

logger = logging.getLogger(__name__)

# Each client loads the machine's TLS certificates when it is built (0.3 s or more, blocking),
# so one is shared by all requests.


@lru_cache(maxsize=2)
def _groq(settings: Settings) -> GroqCompletionProvider:
    return GroqCompletionProvider(settings)


@lru_cache(maxsize=2)
def _gemini_chat(settings: Settings) -> GeminiCompletionProvider:
    return GeminiCompletionProvider(settings)


@lru_cache(maxsize=2)
def build_raw_embedding_provider(settings: Settings) -> EmbeddingProvider:
    """Unthrottled Gemini embedding provider (embeddings always use Gemini)."""
    return GeminiEmbeddingProvider(settings)


def warm_up_providers(settings: Settings) -> None:
    """Build the shared clients before the first request. Blocking; call off the event loop."""
    for build in (get_completion_provider, get_embedding_provider):
        try:
            build(settings)
        except Exception as exc:
            # Chat reports this per request; the rest of the app works without it.
            logger.warning("AI client not built at startup (%s)", type(exc).__name__)


@lru_cache
def get_embedding_rate_limiter(rpm: int, tpm: int) -> SlidingWindowRateLimiter:
    """Process-wide limiter: one quota is shared by every provider instance and caller."""
    return SlidingWindowRateLimiter(rpm, tpm)


def get_embedding_provider(settings: Settings | None = None) -> RateLimitedEmbeddingProvider:
    """Return the selected embedding provider behind the shared rate limiter."""
    settings = settings or get_settings()
    return RateLimitedEmbeddingProvider(
        build_raw_embedding_provider(settings),
        get_embedding_rate_limiter(settings.embedding_rpm, settings.embedding_tpm),
        reserve_requests=settings.embedding_query_reserve_rpm,
        max_attempts=settings.embedding_max_retries,
    )


def get_completion_provider(settings: Settings | None = None) -> CompletionProvider:
    """Return the chat provider selected by ``settings.completion_provider``."""
    settings = settings or get_settings()
    if settings.completion_provider == "gemini":
        return _gemini_chat(settings)
    return _groq(settings)


def get_tool_calling_provider(settings: Settings | None = None) -> ToolCallingProvider | None:
    """The tool-calling chat provider, or ``None`` when the selected one has no tool support."""
    settings = settings or get_settings()
    if settings.completion_provider == "gemini":
        return None
    return _groq(settings)
