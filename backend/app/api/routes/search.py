import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.auth import ReaderDep
from app.core.config import Settings, get_settings
from app.core.exceptions import ProviderError
from app.db.session import get_session_factory
from app.models import Document
from app.schemas.errors import ErrorResponse
from app.schemas.search import SearchRequest, SearchResponse, SearchResult
from app.services.providers.factory import get_embedding_provider
from app.services.request_limits import get_search_limiter
from app.services.retrieval import retrieve_chunks

router = APIRouter(prefix="/search", tags=["search"])

SessionFactory = Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)]
AppSettings = Annotated[Settings, Depends(get_settings)]

_SEARCH_ERRORS: dict[int | str, dict[str, type[ErrorResponse]]] = {
    401: {"model": ErrorResponse},
    404: {"model": ErrorResponse},
    429: {"model": ErrorResponse},
    502: {"model": ErrorResponse},
}


@router.post("", response_model=SearchResponse, responses=_SEARCH_ERRORS)
async def search(
    payload: SearchRequest,
    session_factory: SessionFactory,
    settings: AppSettings,
    user: ReaderDep,
) -> SearchResponse:
    if payload.document_id is not None:
        async with session_factory() as session:
            document = await session.get(Document, payload.document_id)
        if document is None or document.user_id != user.id:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")

    # Every search spends one of the project's ~1,000 free daily embeddings, and API keys make
    # searching easy to script.
    retry_after = get_search_limiter(settings.search_rpm_per_user).check(user.id)
    if retry_after is not None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many searches. Please try again shortly.",
            headers={"Retry-After": str(retry_after)},
        )

    try:
        async with asyncio.timeout(settings.ai_call_timeout_seconds):
            embedding = await get_embedding_provider(settings).embed_query(payload.query)
    except Exception as exc:
        raise ProviderError("Failed to embed the query") from exc

    async with session_factory() as session:
        chunks = await retrieve_chunks(
            session,
            embedding,
            payload.limit,
            user_id=user.id,
            document_id=payload.document_id,
        )
    return SearchResponse(results=[SearchResult.model_validate(chunk) for chunk in chunks])
