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
_HOUR_SECONDS = 3_600.0
_DAY_SECONDS = 86_400.0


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


# The getters are process-wide, so every request shares the same counts.


@lru_cache
def get_search_limiter(per_minute: int) -> UserRateLimiter:
    return UserRateLimiter(per_minute)


@lru_cache
def get_chat_limiters(per_minute: int, per_day: int) -> tuple[UserRateLimiter, UserRateLimiter]:
    """Shortest window first: a refusal there must not use up the daily count."""
    return UserRateLimiter(per_minute), UserRateLimiter(per_day, window_seconds=_DAY_SECONDS)


@lru_cache
def get_upload_limiter(per_hour: int) -> UserRateLimiter:
    return UserRateLimiter(per_hour, window_seconds=_HOUR_SECONDS)
