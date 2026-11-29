"""``Tracer`` that sends spans to Langfuse. Imported only when Langfuse keys are set.

The SDK queues spans in memory (bounded) and exports them from a background thread, so a slow
or unreachable Langfuse doesn't hold up chat. Every call is guarded as well: a tracing failure
is logged and dropped.
"""

import hashlib
import hmac
import logging
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Literal

from langfuse import Langfuse, propagate_attributes
from langfuse.span_filter import is_langfuse_span
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SpanExporter

from app.core.config import Settings
from app.services.pricing import estimate_cost
from app.services.providers.base import TokenUsage
from app.services.tracing import (
    AttributeValue,
    NoopSpan,
    NoopTrace,
    Outcome,
    Span,
    SpanKind,
    Trace,
)

logger = logging.getLogger(__name__)

_EXPORT_TIMEOUT_SECONDS = 5
_OBSERVATION_TYPES: dict[SpanKind, Literal["generation", "embedding", "retriever", "tool"]] = {
    "generation": "generation",
    "embedding": "embedding",
    "retrieval": "retriever",
    "tool": "tool",
}
# Expected ways for a step to stop early.
_WARNING_ERRORS = {"CancelledError", "GeneratorExit", "CompletionTruncatedError"}


@contextmanager
def _guard() -> Iterator[None]:
    """Log and drop any tracing failure."""
    try:
        yield
    except Exception as exc:
        logger.warning("Tracing call failed: %s", type(exc).__name__)


class _LangfuseSpan:
    def __init__(self, observation: Any, model: str | None) -> None:
        self._observation = observation
        self._model = model
        self._metadata: dict[str, AttributeValue] = {}

    def update(self, **attributes: AttributeValue) -> None:
        with _guard():
            self._metadata.update(attributes)
            self._observation.update(metadata=dict(self._metadata))

    def record_usage(self, usage: TokenUsage) -> None:
        with _guard():
            self._observation.update(
                usage_details={"input": usage.prompt_tokens, "output": usage.completion_tokens},
                cost_details=estimate_cost(self._model, usage),
            )

    def end(self, error: str | None = None) -> None:
        with _guard():
            if error is not None:
                level = "WARNING" if error in _WARNING_ERRORS else "ERROR"
                self._observation.update(level=level, status_message=error)
            self._observation.end()


class _LangfuseTrace:
    def __init__(self, root: Any, user_ref: str, name: str) -> None:
        self._root = root
        self._user_ref = user_ref
        self._name = name
        self._metadata: dict[str, AttributeValue] = {}

    def start_span(self, name: str, kind: SpanKind, model: str | None = None) -> Span:
        try:
            # Entered only around this synchronous call, so it never spans an await or yield.
            with propagate_attributes(user_id=self._user_ref, trace_name=self._name):
                observation = self._root.start_observation(
                    name=name,
                    as_type=_OBSERVATION_TYPES[kind],
                    **({"model": model} if model is not None else {}),
                )
        except Exception as exc:
            logger.warning("Tracing call failed: %s", type(exc).__name__)
            return NoopSpan()
        return _LangfuseSpan(observation, model)

    def update(self, **attributes: AttributeValue) -> None:
        with _guard():
            self._metadata.update(attributes)
            self._root.update(metadata=dict(self._metadata))

    def end(self, outcome: Outcome) -> None:
        with _guard():
            self._metadata["outcome"] = outcome
            level = {"ok": "DEFAULT", "error": "ERROR", "cancelled": "WARNING"}[outcome]
            self._root.update(metadata=dict(self._metadata), level=level)
            self._root.end()


class LangfuseTracer:
    def __init__(self, settings: Settings, *, span_exporter: SpanExporter | None = None) -> None:
        if not settings.langfuse_public_key or not settings.langfuse_secret_key:
            raise ValueError("LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY are both required")
        self._secret = settings.langfuse_secret_key.encode()
        # A private provider and filter: by default the SDK registers itself process-wide and
        # also exports other libraries' AI spans, which can contain prompts and answers.
        self._provider = TracerProvider()
        self._client = Langfuse(
            public_key=settings.langfuse_public_key,
            secret_key=settings.langfuse_secret_key,
            base_url=settings.langfuse_base_url,
            environment=settings.app_env,
            timeout=_EXPORT_TIMEOUT_SECONDS,
            tracer_provider=self._provider,
            should_export_span=is_langfuse_span,
            span_exporter=span_exporter,
        )

    def start_trace(self, name: str, user_id: uuid.UUID) -> Trace:
        try:
            user_ref = self._user_ref(user_id)
            with propagate_attributes(user_id=user_ref, trace_name=name):
                root = self._client.start_observation(name=name, as_type="span")
        except Exception as exc:
            logger.warning("Tracing call failed: %s", type(exc).__name__)
            return NoopTrace()
        return _LangfuseTrace(root, user_ref, name)

    def _user_ref(self, user_id: uuid.UUID) -> str:
        """Stable per user, but can't be turned back into the user ID without the secret key."""
        return hmac.new(self._secret, user_id.bytes, hashlib.sha256).hexdigest()[:16]

    def shutdown(self) -> None:
        """Send what is queued. Blocking; call it off the event loop."""
        self._client.shutdown()
        self._provider.shutdown()
