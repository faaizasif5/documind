"""Client for the DocuMind endpoints an API key can use."""

from types import TracebackType
from typing import Any, Self
from uuid import UUID

import httpx
from pydantic import BaseModel, TypeAdapter, ValidationError

from documind_mcp.config import Config

# Render's free tier sleeps when idle and can take about a minute to wake up.
_TIMEOUT = httpx.Timeout(90.0, connect=15.0)


class DocuMindError(Exception):
    """A failure with a message meant for the model and user."""


class Document(BaseModel):
    id: UUID
    filename: str
    page_count: int
    status: str


class Passage(BaseModel):
    document_id: UUID
    filename: str
    page_number: int
    content: str


class SearchResults(BaseModel):
    results: list[Passage]


class Page(BaseModel):
    document_id: UUID
    filename: str
    page_number: int
    page_count: int
    text: str


_DOCUMENTS = TypeAdapter(list[Document])


class DocuMindApi:
    def __init__(
        self, config: Config, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        # Redirects stay off (the httpx default), so the key is only ever sent to api_url.
        self._http = httpx.AsyncClient(
            base_url=config.api_url,
            headers={"Authorization": f"Bearer {config.api_key}"},
            timeout=_TIMEOUT,
            transport=transport,
        )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self._http.aclose()

    async def list_documents(self) -> list[Document]:
        body = await self._request("GET", "/documents")
        return _parse(_DOCUMENTS, body)

    async def search(self, query: str, document_id: UUID | None, limit: int) -> list[Passage]:
        payload: dict[str, Any] = {"query": query, "limit": limit}
        if document_id is not None:
            payload["document_id"] = str(document_id)
        body = await self._request("POST", "/search", json=payload)
        return _parse(TypeAdapter(SearchResults), body).results

    async def read_page(self, document_id: UUID, page_number: int) -> Page:
        body = await self._request("GET", f"/documents/{document_id}/pages/{page_number}")
        return _parse(TypeAdapter(Page), body)

    async def _request(self, method: str, path: str, *, json: Any = None) -> Any:
        try:
            response = await self._http.request(method, path, json=json)
        except httpx.TimeoutException as exc:
            raise DocuMindError(
                "DocuMind took too long to reply. It may be waking up; try again in a minute."
            ) from exc
        except httpx.HTTPError as exc:
            raise DocuMindError("Could not reach DocuMind. Check DOCUMIND_API_URL.") from exc
        if not response.is_success:
            raise DocuMindError(_error_message(response))
        try:
            return response.json()
        except ValueError as exc:
            raise DocuMindError("DocuMind sent an unexpected reply.") from exc


def _parse[T](adapter: TypeAdapter[T], body: Any) -> T:
    try:
        return adapter.validate_python(body)
    except ValidationError as exc:
        raise DocuMindError("DocuMind sent an unexpected reply.") from exc


def _error_message(response: httpx.Response) -> str:
    status = response.status_code
    if status == httpx.codes.UNAUTHORIZED:
        return (
            "DocuMind rejected the API key. It may have been revoked; create a new one in the "
            "user menu > API keys."
        )
    if status == httpx.codes.TOO_MANY_REQUESTS:
        seconds = response.headers.get("Retry-After", "")
        wait = f" Try again in {seconds} seconds." if seconds.isdigit() else ""
        return f"Too many searches.{wait}"
    message = _envelope_message(response)
    if message is None or response.is_redirect:
        return f"DocuMind returned an error (HTTP {status})."
    return message


def _envelope_message(response: httpx.Response) -> str | None:
    """The message from DocuMind's error envelope, if the body is one."""
    try:
        message = response.json()["error"]["message"]
    except (ValueError, KeyError, TypeError):
        return None
    return message if isinstance(message, str) and message else None
