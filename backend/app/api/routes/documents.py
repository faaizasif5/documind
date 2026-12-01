import asyncio
import uuid
from collections.abc import Sequence
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, UploadFile, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import ReaderSession, UserSession
from app.api.limits import refuse_if_over
from app.core.auth import CurrentUserDep, ReaderDep
from app.core.config import Settings, get_settings
from app.models import Document, DocumentStatus
from app.schemas.document import DocumentResponse
from app.schemas.errors import ErrorResponse
from app.schemas.search import PageResponse
from app.services import pdf_extraction
from app.services.job_queue import enqueue_ingestion
from app.services.request_limits import get_upload_limiter
from app.services.retrieval import join_chunks, retrieve_page

router = APIRouter(prefix="/documents", tags=["documents"])

AppSettings = Annotated[Settings, Depends(get_settings)]

_AUTH_ERROR: dict[int | str, dict[str, type[ErrorResponse]]] = {401: {"model": ErrorResponse}}
_NOT_FOUND_ERROR: dict[int | str, dict[str, type[ErrorResponse]]] = {
    401: {"model": ErrorResponse},
    404: {"model": ErrorResponse},
}
_PAGE_ERRORS: dict[int | str, dict[str, type[ErrorResponse]]] = {
    401: {"model": ErrorResponse},
    404: {"model": ErrorResponse},
    409: {"model": ErrorResponse},
}
_UPLOAD_ERRORS: dict[int | str, dict[str, type[ErrorResponse]]] = {
    400: {"model": ErrorResponse},
    401: {"model": ErrorResponse},
    409: {"model": ErrorResponse},
    413: {"model": ErrorResponse},
    415: {"model": ErrorResponse},
    422: {"model": ErrorResponse},
    429: {"model": ErrorResponse},
}


def _owned_or_404(document: Document | None, user_id: uuid.UUID) -> Document:
    """Return the document only if it belongs to ``user_id``; otherwise 404.

    Cross-user access intentionally looks identical to a missing document so we
    do not leak existence across tenants.
    """
    if document is None or document.user_id != user_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")
    return document


async def _require_room(session: AsyncSession, user_id: uuid.UUID, limit: int) -> None:
    """Refuse a user who already has ``limit`` documents."""
    # Held until commit, so simultaneous uploads can't all see room for one more.
    await session.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(str(user_id), 0)))
    )
    count = await session.scalar(
        select(func.count()).select_from(Document).where(Document.user_id == user_id)
    )
    if count is not None and count >= limit:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"You can keep up to {limit} documents. Delete one to upload another.",
        )


@router.post(
    "",
    response_model=DocumentResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses=_UPLOAD_ERRORS,
)
async def upload_document(
    file: UploadFile,
    session: UserSession,
    settings: AppSettings,
    user: CurrentUserDep,
) -> Document:
    if file.content_type != "application/pdf":
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Only PDF files are supported",
        )

    refuse_if_over(
        user.id,
        "You've uploaded too many files.",
        get_upload_limiter(settings.uploads_per_hour_per_user),
    )

    pdf_bytes = await file.read(settings.upload_max_bytes + 1)
    if len(pdf_bytes) == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded file is empty"
        )
    if len(pdf_bytes) > settings.upload_max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="File exceeds the maximum allowed size",
        )

    try:
        page_count = await asyncio.to_thread(pdf_extraction.get_page_count, pdf_bytes)
    except pdf_extraction.PDFExtractionError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Could not read the PDF file",
        ) from exc

    await _require_room(session, user.id, settings.max_documents_per_user)
    document = Document(
        id=uuid.uuid4(),
        user_id=user.id,
        filename=file.filename or "untitled.pdf",
        file_size=len(pdf_bytes),
        page_count=page_count,
        status=DocumentStatus.processing,
    )
    session.add(document)
    # Same transaction as the document: a durable job exists iff the upload succeeded.
    # The ingestion worker picks it up, so the work survives restarts and redeploys.
    enqueue_ingestion(session, document.id, pdf_bytes)
    await session.commit()
    await session.refresh(document)
    return document


@router.get(
    "",
    response_model=list[DocumentResponse],
    responses=_AUTH_ERROR,
)
async def list_documents(session: ReaderSession, user: ReaderDep) -> Sequence[Document]:
    result = await session.execute(
        select(Document).where(Document.user_id == user.id).order_by(Document.created_at.desc())
    )
    return result.scalars().all()


@router.get(
    "/{document_id}",
    response_model=DocumentResponse,
    responses=_NOT_FOUND_ERROR,
)
async def get_document(
    document_id: uuid.UUID,
    session: UserSession,
    user: CurrentUserDep,
) -> Document:
    document = await session.get(Document, document_id)
    return _owned_or_404(document, user.id)


@router.get(
    "/{document_id}/pages/{page_number}",
    response_model=PageResponse,
    responses=_PAGE_ERRORS,
)
async def read_page(
    document_id: uuid.UUID,
    page_number: Annotated[int, Path(ge=1)],
    session: ReaderSession,
    user: ReaderDep,
) -> PageResponse:
    document = _owned_or_404(await session.get(Document, document_id), user.id)
    if document.status is not DocumentStatus.ready:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="The document is not ready to read"
        )
    if page_number > document.page_count:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Page not found")

    chunks = await retrieve_page(session, document.id, page_number, user.id)
    return PageResponse(
        document_id=document.id,
        filename=document.filename,
        page_number=page_number,
        page_count=document.page_count,
        text=join_chunks([chunk.content for chunk in chunks]),
    )


@router.delete(
    "/{document_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=_NOT_FOUND_ERROR,
)
async def delete_document(
    document_id: uuid.UUID,
    session: UserSession,
    user: CurrentUserDep,
) -> None:
    document = await session.get(Document, document_id)
    owned = _owned_or_404(document, user.id)

    # Chunks are removed by the FK ON DELETE CASCADE (passive_deletes=True).
    await session.delete(owned)
    await session.commit()
