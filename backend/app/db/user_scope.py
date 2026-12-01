"""Database sessions limited to one user's rows by Postgres itself (migration 0006).

Each transaction switches to a role that row-level security applies to and names the user.
Both last until the transaction ends, so nothing carries over on a pooled connection, also
behind a transaction pooler.
"""

import uuid
from collections.abc import Callable
from functools import partial

from sqlalchemy import Connection, event, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Session, SessionTransaction

APP_ROLE = "documind_app"
_USER_ID = "user_id"

SessionOpener = Callable[[], AsyncSession]

# One statement, so scoping costs one round trip per transaction.
_ENTER_SCOPE = text(
    "SELECT set_config('role', :role, true), set_config('app.user_id', :user_id, true)"
)


def sessions_for(factory: async_sessionmaker[AsyncSession], user_id: uuid.UUID) -> SessionOpener:
    """Open sessions that can only touch ``user_id``'s rows."""
    return partial(factory, info={_USER_ID: user_id})


@event.listens_for(Session, "after_begin")
def _enter_scope(session: Session, _: SessionTransaction, connection: Connection) -> None:
    user_id = session.info.get(_USER_ID)
    if user_id is not None:
        connection.execute(_ENTER_SCOPE, {"role": APP_ROLE, "user_id": str(user_id)})
