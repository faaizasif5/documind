"""Refusing oversized request bodies before anything reads them.

FastAPI receives and parses the whole body before dependencies run, login included, so a check in
a route comes too late to stop an oversized upload.
"""

from fastapi import HTTPException, status
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.error_handlers import error_response

MESSAGE = "The request is larger than the maximum allowed size"


class BodyLimitMiddleware:
    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self._app = app
        self._max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        declared = dict(scope["headers"]).get(b"content-length", b"")
        if declared.isdigit() and int(declared) > self._max_bytes:
            response = error_response(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, MESSAGE)
            await response(scope, receive, send)
            return

        received = 0

        async def counted() -> Message:
            # A chunked body declares no length.
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > self._max_bytes:
                raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, MESSAGE)
            return message

        await self._app(scope, counted, send)
