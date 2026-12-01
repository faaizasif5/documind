"""Personal API keys: create, list, revoke, and resolve a presented key to its owner."""

import hashlib
import secrets
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ApiKey

KEY_PREFIX = "dm_"
MAX_ACTIVE_KEYS = 5
_KEY_BYTES = 32
_DISPLAY_CHARS = 10
# Avoids a write on every request; "last used" only needs to be roughly right.
_LAST_USED_RESOLUTION = timedelta(minutes=1)


class ApiKeyLimitError(Exception):
    """The user already has the maximum number of active keys."""


def generate_key() -> str:
    return KEY_PREFIX + secrets.token_urlsafe(_KEY_BYTES)


def hash_key(key: str) -> str:
    # A fast hash is enough: keys are 256 random bits, so unlike passwords they can't be
    # guessed offline.
    return hashlib.sha256(key.encode()).hexdigest()


async def create_api_key(
    session: AsyncSession, user_id: uuid.UUID, name: str
) -> tuple[ApiKey, str]:
    """Store a new key and return it with its plaintext, which is never available again."""
    # Serializes creation per user so parallel requests can't exceed the limit. Transaction
    # scoped, so it is safe through the transaction pooler.
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:scope, 0))"),
        {"scope": f"api_keys:{user_id}"},
    )
    active = await session.scalar(
        select(func.count())
        .select_from(ApiKey)
        .where(ApiKey.user_id == user_id, ApiKey.revoked_at.is_(None))
    )
    if (active or 0) >= MAX_ACTIVE_KEYS:
        raise ApiKeyLimitError

    key = generate_key()
    record = ApiKey(user_id=user_id, name=name, prefix=key[:_DISPLAY_CHARS], key_hash=hash_key(key))
    session.add(record)
    await session.commit()
    await session.refresh(record)
    return record, key


async def list_api_keys(session: AsyncSession, user_id: uuid.UUID) -> Sequence[ApiKey]:
    result = await session.execute(
        select(ApiKey)
        .where(ApiKey.user_id == user_id, ApiKey.revoked_at.is_(None))
        .order_by(ApiKey.created_at.desc())
    )
    return result.scalars().all()


async def revoke_api_key(session: AsyncSession, user_id: uuid.UUID, key_id: uuid.UUID) -> bool:
    """Revoke the user's key; False if they have no such active key."""
    revoked = await session.scalar(
        update(ApiKey)
        .where(ApiKey.id == key_id, ApiKey.user_id == user_id, ApiKey.revoked_at.is_(None))
        .values(revoked_at=func.now())
        .returning(ApiKey.id)
    )
    await session.commit()
    return revoked is not None


async def resolve_api_key(session: AsyncSession, key: str) -> uuid.UUID | None:
    """The owner of an active key, or None if it is unknown or revoked."""
    record = await session.scalar(
        select(ApiKey).where(ApiKey.key_hash == hash_key(key), ApiKey.revoked_at.is_(None))
    )
    if record is None:
        return None
    user_id = record.user_id
    now = datetime.now(UTC)
    if record.last_used_at is None or now - record.last_used_at >= _LAST_USED_RESOLUTION:
        await session.execute(update(ApiKey).where(ApiKey.id == record.id).values(last_used_at=now))
    # End the transaction here, so a caller that goes on to an AI call doesn't hold it open.
    await session.commit()
    return user_id
