"""The Langfuse adapter with an in-memory exporter: nothing leaves the process."""

import json
import logging
import os
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator, Sequence
from typing import Any

import pytest
from opentelemetry import trace as otel_trace
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.core.config import Settings, get_settings
from app.services import tracing
from app.services.langfuse_tracer import LangfuseTracer
from app.services.providers.base import TokenUsage
from app.services.tracing import NoopTracer, get_tracer, shutdown_tracing, traced

USER = uuid.UUID("00000000-0000-4000-8000-000000000001")


def _settings(**overrides: Any) -> Settings:
    # The SDK keeps one client per public key, so each test needs its own.
    values: dict[str, Any] = {
        "langfuse_public_key": f"pk-lf-{uuid.uuid4()}",
        "langfuse_secret_key": "sk-lf-test",
        "langfuse_base_url": "http://127.0.0.1:9",
        "app_env": "test",
    }
    return get_settings().model_copy(update=values | overrides)


@pytest.fixture
def exporter() -> InMemorySpanExporter:
    return InMemorySpanExporter()


@pytest.fixture
def tracer(exporter: InMemorySpanExporter) -> Iterator[LangfuseTracer]:
    tracer = LangfuseTracer(_settings(), span_exporter=exporter)
    yield tracer
    tracer.shutdown()


def _flush(tracer: LangfuseTracer, exporter: InMemorySpanExporter) -> dict[str, ReadableSpan]:
    tracer._client.flush()
    return {span.name: span for span in exporter.get_finished_spans()}


def _attribute(span: ReadableSpan, part: str) -> Any:
    assert span.attributes is not None
    [value] = [value for key, value in span.attributes.items() if key.endswith(part)]
    return value


def test_a_question_becomes_one_trace_with_child_spans(
    tracer: LangfuseTracer, exporter: InMemorySpanExporter
) -> None:
    trace = tracer.start_trace("chat", USER)
    trace.update(mode="simple")
    with traced(trace, "retrieve", "retrieval") as span:
        span.update(chunks=5)
    with traced(trace, "answer", "generation", "qwen/test") as span:
        span.record_usage(TokenUsage(900, 40))
    trace.end("ok")

    spans = _flush(tracer, exporter)

    assert set(spans) == {"chat", "retrieve", "answer"}
    root = spans["chat"]
    assert root.context is not None
    for name in ("retrieve", "answer"):
        parent = spans[name].parent
        assert parent is not None and parent.span_id == root.context.span_id
    assert _attribute(spans["retrieve"], "observation.type") == "retriever"
    assert _attribute(spans["retrieve"], "metadata.chunks") in (5, "5")
    assert _attribute(spans["answer"], "observation.type") == "generation"
    assert _attribute(spans["answer"], "model.name") == "qwen/test"
    usage = _attribute(spans["answer"], "usage_details")
    assert '"input": 900' in usage and '"output": 40' in usage
    assert "simple" in str(_attribute(root, "metadata.mode"))
    assert "ok" in str(_attribute(root, "metadata.outcome"))


def test_cost_is_estimated_only_for_models_with_a_known_price(
    tracer: LangfuseTracer, exporter: InMemorySpanExporter
) -> None:
    trace = tracer.start_trace("chat", USER)
    with traced(trace, "answer", "generation", "qwen/qwen3.8-27b") as span:
        span.record_usage(TokenUsage(1_000_000, 500_000))
    with traced(trace, "plan", "generation", "unpriced/model") as span:
        span.record_usage(TokenUsage(10, 10))
    trace.end("ok")

    spans = _flush(tracer, exporter)

    cost = json.loads(_attribute(spans["answer"], "cost_details"))
    assert cost == pytest.approx({"input": 0.80, "output": 2.00})
    assert not any(key.endswith("cost_details") for key in spans["plan"].attributes or {})


def test_user_is_a_stable_reference_and_never_the_real_id(
    tracer: LangfuseTracer, exporter: InMemorySpanExporter
) -> None:
    for user in (USER, USER, uuid.uuid4()):
        trace = tracer.start_trace("chat", user)
        with traced(trace, "plan", "generation", "m"):
            pass
        trace.end("ok")
    tracer._client.flush()
    spans = exporter.get_finished_spans()

    references = [_attribute(span, "user.id") for span in spans]
    assert len(references) == 6
    assert len(set(references)) == 2
    dump = repr([(dict(span.attributes or {}), dict(span.resource.attributes)) for span in spans])
    assert str(USER) not in dump
    assert USER.hex not in dump
    assert "sk-lf-test" not in dump


def test_errors_are_marked_by_type_only(
    tracer: LangfuseTracer, exporter: InMemorySpanExporter
) -> None:
    trace = tracer.start_trace("chat", USER)
    with pytest.raises(RuntimeError), traced(trace, "answer", "generation", "m"):
        raise RuntimeError("SECRET detail")
    with pytest.raises(GeneratorExit), traced(trace, "plan", "generation", "m"):
        raise GeneratorExit
    trace.end("error")

    spans = _flush(tracer, exporter)

    assert _attribute(spans["answer"], "observation.level") == "ERROR"
    assert _attribute(spans["answer"], "status_message") == "RuntimeError"
    assert _attribute(spans["plan"], "observation.level") == "WARNING"
    assert _attribute(spans["chat"], "observation.level") == "ERROR"
    dump = repr(
        [(span.attributes, span.events, span.status.description) for span in spans.values()]
    )
    assert "SECRET" not in dump


def test_only_our_own_spans_are_exported(
    tracer: LangfuseTracer, exporter: InMemorySpanExporter
) -> None:
    # What an instrumented AI library would emit, with the prompt in it.
    for source in (tracer._provider, otel_trace.get_tracer_provider()):
        with source.get_tracer("opentelemetry.instrumentation.groq").start_as_current_span(
            "chat completion", attributes={"gen_ai.prompt": "SECRET"}
        ):
            pass
    trace = tracer.start_trace("chat", USER)
    trace.end("ok")

    assert set(_flush(tracer, exporter)) == {"chat"}


def test_the_process_wide_otel_provider_is_left_alone(tracer: LangfuseTracer) -> None:
    assert otel_trace.get_tracer_provider() is not tracer._provider


class _Broken:
    def __getattr__(self, name: str) -> Any:
        raise RuntimeError("SECRET")


def test_sdk_failures_never_reach_chat(
    tracer: LangfuseTracer, caplog: pytest.LogCaptureFixture
) -> None:
    trace = tracer.start_trace("chat", USER)
    span = trace.start_span("answer", "generation", "m")
    span._observation = _Broken()  # type: ignore[attr-defined]
    span.update(chunks=1)
    span.record_usage(TokenUsage(1, 1))
    span.end()
    trace._root = _Broken()  # type: ignore[attr-defined]
    trace.start_span("plan", "generation").end()
    trace.update(mode="simple")
    trace.end("ok")
    tracer._client = _Broken()  # type: ignore[assignment]
    tracer.start_trace("chat", USER).end("ok")

    assert "Tracing call failed: RuntimeError" in caplog.text
    assert "SECRET" not in caplog.text
    del tracer.__dict__["_client"]
    tracer._client = LangfuseTracer(_settings())._client


class _Outage(SpanExporter):
    """A Langfuse that hangs, then fails."""

    def __init__(self) -> None:
        self.calls = 0

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        self.calls += 1
        time.sleep(0.5)
        return SpanExportResult.FAILURE

    def shutdown(self) -> None:
        pass


def test_an_outage_does_not_slow_chat() -> None:
    outage = _Outage()
    tracer = LangfuseTracer(_settings(), span_exporter=outage)

    started = time.perf_counter()
    for _ in range(50):
        trace = tracer.start_trace("chat", USER)
        for name in ("plan", "embed_query", "retrieve", "answer"):
            with traced(trace, name, "generation", "m") as span:
                span.update(chunks=1)
        trace.end("ok")
    elapsed = time.perf_counter() - started

    # 250 spans. Exporting even one batch inline would take at least 0.5 s.
    assert elapsed < 0.5
    tracer.shutdown()
    assert outage.calls >= 1


@pytest.fixture
def cleared_cache() -> Iterator[None]:
    tracing._langfuse_tracer.cache_clear()
    yield
    tracing._langfuse_tracer.cache_clear()


@pytest.mark.parametrize("missing", ["langfuse_public_key", "langfuse_secret_key"])
def test_both_keys_are_needed(missing: str) -> None:
    assert isinstance(get_tracer(_settings(**{missing: None})), NoopTracer)
    assert isinstance(get_tracer(_settings(**{missing: ""})), NoopTracer)


@pytest.mark.usefixtures("cleared_cache")
async def test_one_tracer_per_process_and_clean_shutdown() -> None:
    settings = _settings()
    tracer = get_tracer(settings)
    assert isinstance(tracer, LangfuseTracer)
    assert get_tracer(settings) is tracer
    await shutdown_tracing(settings)


@pytest.mark.usefixtures("cleared_cache")
def test_a_failing_sdk_turns_tracing_off(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("SECRET")

    monkeypatch.setattr("app.services.langfuse_tracer.Langfuse", broken)
    with caplog.at_level(logging.WARNING):
        assert isinstance(get_tracer(_settings()), NoopTracer)
    assert "SECRET" not in caplog.text


async def test_shutdown_without_tracing_does_nothing() -> None:
    await shutdown_tracing(get_settings())


def test_the_sdk_is_not_loaded_while_tracing_is_off() -> None:
    code = (
        "import sys, app.main; from app.core.config import get_settings; "
        "from app.services.tracing import get_tracer; get_tracer(get_settings()); "
        "sys.exit('langfuse' in sys.modules)"
    )
    # Windows drops empty variables on inheritance, and the child would read real keys from .env.
    env = dict(os.environ)
    assert env["LANGFUSE_PUBLIC_KEY"] == env["LANGFUSE_SECRET_KEY"] == ""
    result = subprocess.run([sys.executable, "-c", code], env=env, timeout=120)
    assert result.returncode == 0
