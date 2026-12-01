"""Requests use sessions limited to their user, and never hold one open across an AI call."""

import importlib
import pkgutil
import uuid
from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import pytest
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute

from app.api import routes as routes_package
from app.api.routes import chat as chat_route
from app.core.auth import CurrentUser, get_current_user, get_reader
from app.db.session import get_db_session, get_session_factory
from app.db.user_scope import sessions_for
from app.main import create_app
from app.models import Document, DocumentStatus
from app.services.retrieval import RetrievedChunk
from tests.doubles import FakeSessions

USER = uuid.UUID("00000000-0000-4000-8000-000000000001")


def _unscoped_parents(dependant: Dependant) -> Iterator[Any]:
    """Whatever asks directly for a session, or factory, that isn't limited to a user."""
    for child in dependant.dependencies:
        if child.call in (get_db_session, get_session_factory):
            yield dependant.call
        yield from _unscoped_parents(child)


def _routes() -> list[APIRoute]:
    # Not app.routes: newer FastAPI nests included routers there instead of listing their routes.
    modules = [
        importlib.import_module(f"{routes_package.__name__}.{module.name}")
        for module in pkgutil.iter_modules(routes_package.__path__)
    ]
    return [r for module in modules for r in module.router.routes if isinstance(r, APIRoute)]


def test_the_scope_check_sees_every_route() -> None:
    served = [method for path in create_app().openapi()["paths"].values() for method in path]
    assert len(_routes()) == len(served) > 0


@pytest.mark.parametrize("route", _routes(), ids=lambda r: f"{sorted(r.methods)[0]} {r.path}")
def test_routes_do_not_use_unscoped_sessions(route: APIRoute) -> None:
    # A presented API key has to be looked up before the user is known.
    allowed = {get_reader.__name__, "get_user_sessions", "get_reader_sessions"}
    parents = {parent.__name__ for parent in _unscoped_parents(route.dependant)}
    assert parents <= allowed


def test_sessions_carry_the_user() -> None:
    opened: list[dict[str, Any]] = []
    sessions_for(lambda **kw: opened.append(kw), USER)()  # type: ignore[arg-type]
    assert opened == [{"info": {"user_id": USER}}]


async def test_chat_holds_no_session_during_ai_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    document = Document(
        id=uuid.uuid4(),
        user_id=USER,
        filename="a.pdf",
        file_size=1,
        page_count=1,
        status=DocumentStatus.ready,
    )

    class Session:
        async def get(self, *_a: Any) -> Document:
            return document

    sessions = FakeSessions(Session())
    open_during: dict[str, int] = {}

    class Embedder:
        async def embed_query(self, _text: str) -> list[float]:
            open_during["embed"] = sessions.open
            return [0.1]

    class Completion:
        async def stream_completion(self, _system: str, user: str) -> AsyncIterator[str]:
            step = "plan" if user.endswith("Search queries:") else "answer"
            open_during[step] = sessions.open
            yield "q"

    async def retrieve(*_a: Any, **_k: Any) -> list[RetrievedChunk]:
        open_during["retrieve"] = sessions.open
        return [RetrievedChunk(document.id, "a.pdf", 1, 0, "text")]

    async def user() -> CurrentUser:
        return CurrentUser(id=USER)

    monkeypatch.setattr(chat_route, "get_embedding_provider", lambda _s: Embedder())
    monkeypatch.setattr(chat_route, "get_completion_provider", lambda _s: Completion())
    monkeypatch.setattr(chat_route, "retrieve_chunks", retrieve)
    app = create_app()
    app.dependency_overrides[get_current_user] = user
    app.dependency_overrides[get_session_factory] = lambda: sessions
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test/api/v1") as client:
        response = await client.post(
            "/chat", json={"question": "q?", "document_id": str(document.id)}
        )

    assert response.status_code == 200
    assert open_during == {"plan": 0, "embed": 0, "retrieve": 1, "answer": 0}
