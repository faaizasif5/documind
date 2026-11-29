"""Per-user request limiter (fake clock)."""

import uuid

from app.services.request_limits import UserRateLimiter

ALICE = uuid.uuid4()
BOB = uuid.uuid4()


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_refuses_over_the_limit_and_says_how_long_to_wait() -> None:
    clock = _Clock()
    limiter = UserRateLimiter(2, window_seconds=60, clock=clock)
    assert limiter.check(ALICE) is None
    clock.now = 10
    assert limiter.check(ALICE) is None
    clock.now = 15.5
    assert limiter.check(ALICE) == 45


def test_requests_leave_the_window() -> None:
    clock = _Clock()
    limiter = UserRateLimiter(1, window_seconds=60, clock=clock)
    assert limiter.check(ALICE) is None
    clock.now = 59.9
    assert limiter.check(ALICE) == 1
    clock.now = 60
    assert limiter.check(ALICE) is None


def test_refused_requests_do_not_extend_the_wait() -> None:
    clock = _Clock()
    limiter = UserRateLimiter(1, window_seconds=60, clock=clock)
    limiter.check(ALICE)
    for second in range(1, 60):
        clock.now = second
        assert limiter.check(ALICE) is not None
    clock.now = 60
    assert limiter.check(ALICE) is None


def test_users_are_limited_separately() -> None:
    limiter = UserRateLimiter(1, clock=_Clock())
    assert limiter.check(ALICE) is None
    assert limiter.check(BOB) is None
    assert limiter.check(ALICE) is not None


def test_idle_users_are_forgotten() -> None:
    clock = _Clock()
    limiter = UserRateLimiter(1, window_seconds=60, clock=clock)
    limiter.check(ALICE)
    clock.now = 60
    limiter.check(BOB)
    assert set(limiter._requests) == {BOB}
