"""Turning a per-user limit into a 429 that says when to try again."""

import math
import uuid

from fastapi import HTTPException, status

from app.services.request_limits import UserRateLimiter


def refuse_if_over(user_id: uuid.UUID, message: str, *limiters: UserRateLimiter) -> None:
    """Count one request against each limiter in order, stopping at the first that refuses."""
    for limiter in limiters:
        retry_after = limiter.check(user_id)
        if retry_after is not None:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"{message} Please try again in {describe_wait(retry_after)}.",
                headers={"Retry-After": str(retry_after)},
            )


def describe_wait(seconds: int) -> str:
    if seconds < 60:
        return _count(seconds, "second")
    if seconds <= 3_540:
        return _count(math.ceil(seconds / 60), "minute")
    return _count(math.ceil(seconds / 3_600), "hour")


def _count(number: int, unit: str) -> str:
    return f"{number} {unit}" if number == 1 else f"{number} {unit}s"
