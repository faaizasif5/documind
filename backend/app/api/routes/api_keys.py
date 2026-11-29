import uuid
from collections.abc import Sequence
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import CurrentUserDep
from app.db.session import get_db_session
from app.models import ApiKey
from app.schemas.api_key import ApiKeyCreate, ApiKeyCreatedResponse, ApiKeyResponse
from app.schemas.errors import ErrorResponse
from app.services import api_keys

# Signed-in users only (CurrentUserDep): a key must not be able to create or revoke keys.
router = APIRouter(prefix="/api-keys", tags=["api-keys"])

DbSession = Annotated[AsyncSession, Depends(get_db_session)]

_AUTH_ERROR: dict[int | str, dict[str, type[ErrorResponse]]] = {401: {"model": ErrorResponse}}
_CREATE_ERRORS: dict[int | str, dict[str, type[ErrorResponse]]] = {
    401: {"model": ErrorResponse},
    409: {"model": ErrorResponse},
    422: {"model": ErrorResponse},
}
_NOT_FOUND_ERROR: dict[int | str, dict[str, type[ErrorResponse]]] = {
    401: {"model": ErrorResponse},
    404: {"model": ErrorResponse},
}


@router.post(
    "",
    response_model=ApiKeyCreatedResponse,
    status_code=status.HTTP_201_CREATED,
    responses=_CREATE_ERRORS,
)
async def create_api_key(
    body: ApiKeyCreate, session: DbSession, user: CurrentUserDep
) -> ApiKeyCreatedResponse:
    try:
        record, key = await api_keys.create_api_key(session, user.id, body.name)
    except api_keys.ApiKeyLimitError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"You can have at most {api_keys.MAX_ACTIVE_KEYS} active API keys",
        ) from exc
    return ApiKeyCreatedResponse(
        id=record.id,
        name=record.name,
        prefix=record.prefix,
        created_at=record.created_at,
        last_used_at=record.last_used_at,
        key=key,
    )


@router.get("", response_model=list[ApiKeyResponse], responses=_AUTH_ERROR)
async def list_api_keys(session: DbSession, user: CurrentUserDep) -> Sequence[ApiKey]:
    return await api_keys.list_api_keys(session, user.id)


@router.delete("/{key_id}", status_code=status.HTTP_204_NO_CONTENT, responses=_NOT_FOUND_ERROR)
async def revoke_api_key(key_id: uuid.UUID, session: DbSession, user: CurrentUserDep) -> None:
    if not await api_keys.revoke_api_key(session, user.id, key_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API key not found")
