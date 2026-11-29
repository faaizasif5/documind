"""Per-user request limits for endpoints that spend a shared AI quota.

Unlike ``SlidingWindowRateLimiter``, which makes our own outbound calls wait, this refuses a
caller who is over the limit. State is per process, which is enough for a single instance.
"""

import math
import time
import uuid
from collections import deque
from collections.abc import Callable
from functools import lru_cache

_WINDOW_SECONDS = 60.0


class UserRateLimiter:
    """At most ``max_requests`` per user in any trailing window."""

    def __init__(
        self,
        max_requests: int,
        *,
        window_seconds: float = _WINDOW_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max_requests = max_requests
        self._window = window_seconds
        self._clock = clock
        self._requests: dict[uuid.UUID, deque[float]] = {}

    def check(self, user_id: uuid.UUID) -> int | None:
        """Count a request; return seconds to wait if the user is over the limit, else None."""
        now = self._clock()
        self._forget_idle_users(now)
        times = self._requests.setdefault(user_id, deque())
        while times and times[0] + self._window <= now:
            times.popleft()
        if len(times) >= self._max_requests:
            return max(1, math.ceil(times[0] + self._window - now))
        times.append(now)
        return None

    def _forget_idle_users(self, now: float) -> None:
        idle = [user for user, times in self._requests.items() if times[-1] + self._window <= now]
        for user in idle:
            del self._requests[user]


@lru_cache
def get_search_limiter(max_requests: int) -> UserRateLimiter:
    """Process-wide, so every request shares the same counts."""
    return UserRateLimiter(max_requests)
