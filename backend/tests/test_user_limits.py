"""Per-user limits on chat and uploads, and the request size limit (DB-free)."""

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.types import Message

from app.api.limits import describe_wait
from app.api.routes import chat as chat_route
from app.api.routes import documents as documents_route
from app.core.auth import CurrentUser, get_current_user
from app.core.body_limit import BodyLimitMiddleware
from app.core.config import get_settings
from app.db.session import get_session_factory
from app.main import create_app
from app.services.request_limits import UserRateLimiter, get_chat_limiters
from tests.doubles import fake_sessions

QUESTION = {"question": "What is it?", "document_id": str(uuid.uuid4())}
ORIGIN = "http://localhost:3000"


class _NoDocuments:
    async def get(self, _model: Any, _pk: Any) -> None:
        return None


def _app(user_id: uuid.UUID | None = None) -> FastAPI:
    """Without a user, requests are unauthenticated."""
    app = create_app()
    app.dependency_overrides[get_session_factory] = fake_sessions(_NoDocuments())
    if user_id is not None:
        user = CurrentUser(id=user_id)
        app.dependency_overrides[get_current_user] = lambda: user
    return app


def _upload(
    client: TestClient, content: bytes = b"not a pdf", kind: str = "application/pdf"
) -> Any:
    return client.post("/api/v1/documents", files={"file": ("a.pdf", content, kind)})


def test_waits_are_described_in_the_largest_fitting_unit() -> None:
    assert describe_wait(1) == "1 second"
    assert describe_wait(59) == "59 seconds"
    assert describe_wait(60) == "1 minute"
    assert describe_wait(61) == "2 minutes"
    assert describe_wait(3_599) == "1 hour"
    assert describe_wait(3_601) == "2 hours"


def test_chat_over_the_limit_is_a_friendly_429(monkeypatch: pytest.MonkeyPatch) -> None:
    limiters = (UserRateLimiter(1), UserRateLimiter(5))
    monkeypatch.setattr(chat_route, "get_chat_limiters", lambda *_: limiters)
    client = TestClient(_app(uuid.uuid4()))

    # The document doesn't exist, so no AI provider is reached.
    assert client.post("/api/v1/chat", json=QUESTION).status_code == 404
    refused = client.post("/api/v1/chat", json=QUESTION)

    assert refused.status_code == 429
    assert refused.json()["error"]["code"] == "rate_limited"
    assert "Please try again in" in refused.json()["error"]["message"]
    assert 1 <= int(refused.headers["retry-after"]) <= 60


def test_a_minute_refusal_does_not_use_up_the_day(monkeypatch: pytest.MonkeyPatch) -> None:
    limiters = get_chat_limiters(1, 2)
    monkeypatch.setattr(chat_route, "get_chat_limiters", lambda *_: limiters)
    user_id = uuid.uuid4()
    client = TestClient(_app(user_id))

    for _ in range(5):
        client.post("/api/v1/chat", json=QUESTION)

    _, daily = limiters
    assert daily.check(user_id) is None
    assert daily.check(user_id) is not None


def test_uploads_over_the_limit_are_429_and_other_users_are_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    limiter = UserRateLimiter(1)
    monkeypatch.setattr(documents_route, "get_upload_limiter", lambda *_: limiter)
    client = TestClient(_app(uuid.uuid4()))

    assert _upload(client, kind="text/plain").status_code == 415  # not counted
    assert _upload(client).status_code == 422
    assert _upload(client).status_code == 429
    assert _upload(TestClient(_app(uuid.uuid4()))).status_code == 422


def test_a_file_just_over_the_limit_is_413() -> None:
    content = b"x" * (get_settings().upload_max_bytes + 1)
    response = _upload(TestClient(_app(uuid.uuid4())), content)
    assert response.status_code == 413
    assert response.json()["error"]["message"] == "File exceeds the maximum allowed size"


def test_an_oversized_body_is_refused_before_login_is_checked() -> None:
    content = b"x" * (get_settings().upload_max_bytes + 200_000)
    response = TestClient(_app()).post(
        "/api/v1/documents",
        files={"file": ("a.pdf", content, "application/pdf")},
        headers={"Origin": ORIGIN},
    )

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "payload_too_large"
    assert response.headers["access-control-allow-origin"] == ORIGIN


def test_a_body_without_a_declared_length_is_also_refused() -> None:
    def chunks() -> Iterator[bytes]:
        yield b'--b\r\nContent-Disposition: form-data; name="file"; filename="a.pdf"\r\n\r\n'
        for _ in range(12):
            yield b"x" * 1_000_000

    response = TestClient(_app()).post(
        "/api/v1/documents",
        content=chunks(),
        headers={"Content-Type": "multipart/form-data; boundary=b"},
    )

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "payload_too_large"


async def test_a_declared_oversize_is_refused_without_reading_the_body() -> None:
    sent: list[Message] = []

    async def receive() -> Message:
        raise AssertionError("the body was read")

    async def send(message: Message) -> None:
        sent.append(message)

    limited = BodyLimitMiddleware(create_app(), max_bytes=10)
    scope = {"type": "http", "headers": [(b"content-length", b"11")]}
    await limited(scope, receive, send)

    assert sent[0]["status"] == 413
