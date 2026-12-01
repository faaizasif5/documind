"""Tools the chat agent can call, always scoped to one user.

The model sees short document labels (``D1``, ``D2``…) instead of UUIDs: they cost fewer
tokens, can't be mangled, and only the user's own documents ever get one, so another user's
document can't even be named. Tool output shown to the model is trimmed to fit Groq's
8K tokens/minute budget; the full chunks are kept separately as evidence for the answer.

Each call opens its own short DB session, because the agent calls the model between tools
and a session held across those calls would keep a transaction open on the pooler.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, ValidationError
from sqlalchemy import select

from app.db.user_scope import SessionOpener
from app.models import Document
from app.services.providers.base import EmbeddingProvider, ToolCall, ToolSpec
from app.services.retrieval import RetrievedChunk, retrieve_chunks, retrieve_page
from app.services.untrusted import new_boundary, one_line, quote

SEARCH_RESULTS = 4
SEARCH_EXCERPT_CHARS = 500
PAGE_CHARS = 2000
MAX_QUERY_CHARS = 300

LIST_DOCUMENTS = ToolSpec(
    name="list_documents",
    description="List the user's documents with their labels (D1, D2, ...) and page counts.",
    parameters={"type": "object", "properties": {}},
)
SEARCH_DOCUMENTS = ToolSpec(
    name="search_documents",
    description=(
        "Search the user's documents by meaning. Returns short excerpts with document label "
        "and page. Use one focused query per distinct thing you need."
    ),
    parameters={
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "What to look for."},
            "document": {
                "type": "string",
                "description": "Optional label (e.g. D2) to search only that document.",
            },
        },
        "required": ["query"],
    },
)
READ_PAGE = ToolSpec(
    name="read_page",
    description="Read the full text of one page, e.g. to see the context around an excerpt.",
    parameters={
        "type": "object",
        "properties": {
            "document": {"type": "string", "description": "Document label, e.g. D1."},
            "page": {"type": "integer", "description": "1-based page number."},
        },
        "required": ["document", "page"],
    },
)
AGENT_TOOLS = (LIST_DOCUMENTS, SEARCH_DOCUMENTS, READ_PAGE)


def _reject_bool(value: Any) -> Any:
    # Pydantic would read True as page 1.
    if isinstance(value, bool):
        raise ValueError("not a page number")
    return value


def _blank_to_none(value: Any) -> Any:
    return None if value == "" else value


class _SearchArgs(BaseModel):
    query: str
    document: Annotated[str | None, BeforeValidator(_blank_to_none)] = None


class _ReadPageArgs(BaseModel):
    document: str
    page: Annotated[int, BeforeValidator(_reject_bool)]


@dataclass(frozen=True, slots=True)
class DocumentRef:
    label: str
    document_id: uuid.UUID
    filename: str
    page_count: int


@dataclass(slots=True)
class ToolResult:
    """What the model sees (``content``) and the chunks it surfaced as evidence."""

    content: str
    chunks: list[RetrievedChunk] = field(default_factory=list)


def _trim(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit].rstrip() + " …"


def _invalid(tool: ToolSpec, exc: ValidationError) -> ToolResult:
    """Name the bad arguments, so the model can fix its call."""
    names = sorted({str(error["loc"][0]) for error in exc.errors() if error["loc"]})
    return ToolResult(f"Error: {tool.name} got missing or invalid arguments: {', '.join(names)}.")


class AgentToolbox:
    """Runs the agent's tool calls for ``user_id`` (optionally limited to one document)."""

    def __init__(
        self,
        sessions: SessionOpener,
        embedder: EmbeddingProvider,
        user_id: uuid.UUID,
        document_id: uuid.UUID | None = None,
    ) -> None:
        self._sessions = sessions
        self._embedder = embedder
        self._user_id = user_id
        self._document_id = document_id
        self._refs: dict[str, DocumentRef] | None = None
        self._boundary = new_boundary()

    @property
    def specs(self) -> Sequence[ToolSpec]:
        return AGENT_TOOLS

    async def run(self, call: ToolCall) -> ToolResult:
        """Run one call. Bad input comes back as an error message the model can act on."""
        if call.arguments is None:
            return ToolResult(f"Error: the arguments for {call.name} were not valid JSON.")
        if call.name == LIST_DOCUMENTS.name:
            return await self._list_documents()
        if call.name == SEARCH_DOCUMENTS.name:
            return await self._search(call.arguments)
        if call.name == READ_PAGE.name:
            return await self._read_page(call.arguments)
        return ToolResult(f"Error: there is no tool named {call.name!r}.")

    async def document_refs(self) -> dict[str, DocumentRef]:
        if self._refs is None:
            stmt = (
                select(Document.id, Document.filename, Document.page_count)
                .where(Document.user_id == self._user_id)
                .order_by(Document.created_at, Document.id)
            )
            if self._document_id is not None:
                stmt = stmt.where(Document.id == self._document_id)
            async with self._sessions() as session:
                rows = (await session.execute(stmt)).tuples().all()
            self._refs = {
                f"D{n}": DocumentRef(f"D{n}", doc_id, filename, page_count)
                for n, (doc_id, filename, page_count) in enumerate(rows, start=1)
            }
        return self._refs

    async def label_for(self, document_id: uuid.UUID) -> str | None:
        for ref in (await self.document_refs()).values():
            if ref.document_id == document_id:
                return ref.label
        return None

    async def _resolve(self, label: str) -> DocumentRef | None:
        return (await self.document_refs()).get(label.strip().upper())

    async def _list_documents(self) -> ToolResult:
        refs = await self.document_refs()
        if not refs:
            return ToolResult("The user has no documents.")
        lines = [
            f"{ref.label}: {one_line(ref.filename)} ({ref.page_count} pages)"
            for ref in refs.values()
        ]
        return ToolResult("\n".join(lines))

    async def _search(self, arguments: dict[str, Any]) -> ToolResult:
        try:
            args = _SearchArgs.model_validate(arguments)
        except ValidationError as exc:
            return _invalid(SEARCH_DOCUMENTS, exc)
        query = args.query.strip()
        if not query:
            return ToolResult("Error: search_documents needs a non-empty 'query'.")
        document_id = self._document_id
        if args.document is not None:
            ref = await self._resolve(args.document)
            if ref is None:
                return ToolResult(f"Error: document {args.document!r} not found.")
            document_id = ref.document_id

        embedding = await self._embedder.embed_query(query[:MAX_QUERY_CHARS])
        async with self._sessions() as session:
            chunks = await retrieve_chunks(
                session, embedding, SEARCH_RESULTS, user_id=self._user_id, document_id=document_id
            )
        if not chunks:
            return ToolResult("No matching passages.")
        blocks = []
        for chunk in chunks:
            label = await self.label_for(chunk.document_id) or "?"
            header = f"[{label} · {one_line(chunk.filename)} · page {chunk.page_number}]"
            excerpt = _trim(chunk.content, SEARCH_EXCERPT_CHARS)
            blocks.append(f"{header}\n{quote(excerpt, self._boundary)}")
        return ToolResult("\n\n".join(blocks), chunks)

    async def _read_page(self, arguments: dict[str, Any]) -> ToolResult:
        try:
            args = _ReadPageArgs.model_validate(arguments)
        except ValidationError as exc:
            return _invalid(READ_PAGE, exc)
        ref = await self._resolve(args.document)
        if ref is None:
            return ToolResult(f"Error: document {args.document!r} not found.")
        page = args.page
        if not 1 <= page <= ref.page_count:
            return ToolResult(f"Error: {ref.label} has pages 1 to {ref.page_count}.")

        async with self._sessions() as session:
            chunks = await retrieve_page(session, ref.document_id, page, self._user_id)
        if not chunks:
            return ToolResult(f"{ref.label} page {page} has no text.")
        text = _trim(" ".join(chunk.content for chunk in chunks), PAGE_CHARS)
        header = f"[{ref.label} · {one_line(ref.filename)} · page {page}]"
        return ToolResult(f"{header}\n{quote(text, self._boundary)}", chunks)
