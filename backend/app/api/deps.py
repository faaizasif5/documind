"""Database access for routes, limited to the caller's rows.

Routes use these rather than ``get_db_session``, which is not limited to a user.
"""

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.auth import CurrentUserDep, ReaderDep
from app.db.session import get_session_factory
from app.db.user_scope import SessionOpener, sessions_for

_Factory = Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)]


def get_user_sessions(factory: _Factory, user: CurrentUserDep) -> SessionOpener:
    return sessions_for(factory, user.id)


def get_reader_sessions(factory: _Factory, user: ReaderDep) -> SessionOpener:
    return sessions_for(factory, user.id)


# Several short sessions, for work around AI calls.
UserSessions = Annotated[SessionOpener, Depends(get_user_sessions)]
ReaderSessions = Annotated[SessionOpener, Depends(get_reader_sessions)]


async def get_user_session(sessions: UserSessions) -> AsyncIterator[AsyncSession]:
    async with sessions() as session:
        yield session


async def get_reader_session(sessions: ReaderSessions) -> AsyncIterator[AsyncSession]:
    async with sessions() as session:
        yield session


UserSession = Annotated[AsyncSession, Depends(get_user_session)]
ReaderSession = Annotated[AsyncSession, Depends(get_reader_session)]
