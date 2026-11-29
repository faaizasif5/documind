import asyncio
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.auth import CurrentUserDep
from app.core.config import Settings, get_settings
from app.core.exceptions import ProviderError
from app.db.session import get_db_session, get_session_factory
from app.models import Document
from app.schemas.chat import ChatRequest
from app.schemas.errors import ErrorResponse
from app.services.agent import stream_agent_chat
from app.services.agent_tools import AgentToolbox
from app.services.deadline import Deadline, stream_until
from app.services.providers.base import (
    CompletionProvider,
    EmbeddingProvider,
    ToolCallingProvider,
)
from app.services.providers.factory import (
    get_completion_provider,
    get_embedding_provider,
    get_tool_calling_provider,
)
from app.services.query_planning import plan_queries, retrieval_queries
from app.services.rag import sse_event, stream_chat_response
from app.services.retrieval import RetrievedChunk, merge_round_robin, retrieve_chunks

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/chat", tags=["chat"])

DbSession = Annotated[AsyncSession, Depends(get_db_session)]
SessionFactory = Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)]
AppSettings = Annotated[Settings, Depends(get_settings)]

DEADLINE_MESSAGE = "The answer took too long, so it was stopped. Please try again."

# Disable proxy/server buffering so tokens reach the client as they stream.
_SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}

_CHAT_ERRORS: dict[int | str, dict[str, type[ErrorResponse]]] = {
    401: {"model": ErrorResponse},
    404: {"model": ErrorResponse},
    502: {"model": ErrorResponse},
}


async def _require_owned_document(
    session: AsyncSession,
    document_id: uuid.UUID,
    user_id: uuid.UUID,
) -> Document:
    """Load ``document_id`` if it belongs to ``user_id``; otherwise 404 (not 403)."""
    document = await session.get(Document, document_id)
    if document is None or document.user_id != user_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found",
        )
    return document


@router.post("", responses=_CHAT_ERRORS)
async def chat(
    payload: ChatRequest,
    session: DbSession,
    session_factory: SessionFactory,
    settings: AppSettings,
    user: CurrentUserDep,
) -> StreamingResponse:
    deadline = Deadline(settings.chat_deadline_seconds)
    limit = asyncio.timeout_at(deadline.at)
    try:
        async with limit:
            events = await _prepare(payload, session, session_factory, settings, user.id)
    except TimeoutError as exc:
        if not limit.expired():
            raise
        raise ProviderError(DEADLINE_MESSAGE) from exc

    return StreamingResponse(
        stream_until(
            events,
            deadline,
            on_timeout=(
                sse_event("error", {"message": DEADLINE_MESSAGE}),
                sse_event("done", {}),
            ),
        ),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


async def _prepare(
    payload: ChatRequest,
    session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    user_id: uuid.UUID,
) -> AsyncIterator[str]:
    """The work before the stream starts; returns the events to stream."""
    # Optional document scope: reject cross-user IDs before any embedding work.
    if payload.document_id is not None:
        await _require_owned_document(session, payload.document_id, user_id)

    try:
        completion_provider = get_completion_provider(settings)
        embedding_provider = get_embedding_provider(settings)
    except Exception as exc:
        raise ProviderError("Failed to initialize the AI providers") from exc

    tool_provider = _tool_provider(settings) if payload.mode != "simple" else None
    if payload.mode == "agent" and tool_provider is not None:
        # The agent plans its own searches, so the planning call would be wasted quota.
        search_queries = [payload.question]
    else:
        search_queries = await _search_queries(completion_provider, payload)
    searched = retrieval_queries(payload.question, payload.history, search_queries)

    use_agent = tool_provider is not None and (payload.mode == "agent" or len(search_queries) > 1)
    if tool_provider is not None and use_agent:
        return _agent_events(
            payload,
            settings,
            session_factory,
            user_id,
            completion_provider,
            embedding_provider,
            tool_provider,
            searched,
        )

    # DB + embedding work happens here (request scope) before streaming starts,
    # so provider failures surface as a proper 502 rather than a broken stream.
    chunks = await _search(session, embedding_provider, searched, payload, user_id)

    return stream_chat_response(
        completion_provider,
        payload.question,
        chunks,
        history=payload.history,
        search_queries=search_queries,
    )


def _agent_events(
    payload: ChatRequest,
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    user_id: uuid.UUID,
    completion_provider: CompletionProvider,
    embedding_provider: EmbeddingProvider,
    tool_provider: ToolCallingProvider,
    fallback_queries: list[str],
) -> AsyncIterator[str]:
    async def fallback_search() -> list[RetrievedChunk]:
        async with session_factory() as session:
            return await _search(session, embedding_provider, fallback_queries, payload, user_id)

    toolbox = AgentToolbox(session_factory, embedding_provider, user_id, payload.document_id)
    return stream_agent_chat(
        tool_provider=tool_provider,
        completion_provider=completion_provider,
        toolbox=toolbox,
        question=payload.question,
        history=payload.history,
        fallback_search=fallback_search,
        max_rounds=settings.agent_max_rounds,
        token_budget=settings.agent_token_budget,
        max_evidence=settings.agent_max_evidence_chunks,
    )


async def _search(
    session: AsyncSession,
    embedding_provider: EmbeddingProvider,
    queries: list[str],
    payload: ChatRequest,
    user_id: uuid.UUID,
) -> list[RetrievedChunk]:
    try:
        embeddings = [await embedding_provider.embed_query(query) for query in queries]
    except Exception as exc:
        raise ProviderError("Failed to embed the question") from exc
    result_lists = [
        await retrieve_chunks(
            session, embedding, payload.top_k, user_id=user_id, document_id=payload.document_id
        )
        for embedding in embeddings
    ]
    return merge_round_robin(result_lists, payload.top_k)


def _tool_provider(settings: Settings) -> ToolCallingProvider | None:
    try:
        return get_tool_calling_provider(settings)
    except Exception:
        logger.warning("Tool-calling provider unavailable; using the simple path", exc_info=True)
        return None


async def _search_queries(provider: CompletionProvider, payload: ChatRequest) -> list[str]:
    """Plan the search queries; on any failure, search with the question as asked.

    A failed plan only makes retrieval a little worse, so it must never fail the chat.
    """
    try:
        return await plan_queries(provider, payload.question, payload.history)
    except Exception:
        logger.warning("Query planning failed; searching with the raw question", exc_info=True)
        return [payload.question]
