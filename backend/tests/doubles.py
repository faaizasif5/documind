"""Stand-ins shared by tests."""

from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any


class FakeSessions:
    """A session factory that always opens ``session``, counting how many are open."""

    def __init__(self, session: Any = None) -> None:
        self._session = session
        self.open = 0

    def __call__(self, **_kw: Any) -> AbstractAsyncContextManager[Any]:
        return self._opened()

    @asynccontextmanager
    async def _opened(self) -> AsyncIterator[Any]:
        self.open += 1
        try:
            yield self._session
        finally:
            self.open -= 1


def fake_sessions(session: Any = None) -> Callable[[], FakeSessions]:
    """For ``app.dependency_overrides[get_session_factory]``."""
    return lambda: FakeSessions(session)
