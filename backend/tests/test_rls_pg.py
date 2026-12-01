"""Row-level security, against the real migrations in throwaway databases.

Skipped unless TEST_DATABASE_URL points at a local Postgres with pgvector.
"""

import os
import uuid
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import delete, func, make_url, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.db.user_scope import APP_ROLE, sessions_for
from app.models import ApiKey, Chunk, Document, DocumentStatus, IngestionJob
from app.services.job_queue import JobQueue
from tests.pg import alembic, run_admin, unique_name, url_for

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL, reason="TEST_DATABASE_URL not set (needs Postgres + pgvector)"
)

USER = uuid.UUID("00000000-0000-4000-8000-000000000001")
OTHER = uuid.UUID("00000000-0000-4000-8000-000000000002")
TABLES = ("documents", "chunks", "ingestion_jobs")
SEEDED = (Document, Chunk, ApiKey)

Factory = async_sessionmaker[AsyncSession]


@pytest.fixture
async def empty_url() -> AsyncIterator[str]:
    """A database with no migrations applied."""
    assert TEST_DATABASE_URL is not None
    server = make_url(TEST_DATABASE_URL)
    name = unique_name("rls")
    await run_admin(server, f"CREATE DATABASE {name}")
    yield url_for(server, name)
    await run_admin(server, f"DROP DATABASE {name} WITH (FORCE)")


@pytest.fixture
async def public_role() -> AsyncIterator[str]:
    """A role like Supabase's ``anon``, which has every table privilege."""
    assert TEST_DATABASE_URL is not None
    server = make_url(TEST_DATABASE_URL)
    role = unique_name("rls_public")
    await run_admin(server, f"CREATE ROLE {role} NOLOGIN")
    yield role
    await run_admin(server, f"DROP ROLE {role}")


@pytest.fixture
async def engine(migrated_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(migrated_url, poolclass=NullPool)
    yield engine
    await engine.dispose()


@pytest.fixture
async def factory(engine: AsyncEngine) -> Factory:
    factory = async_sessionmaker(engine, expire_on_commit=False)
    for user in (USER, OTHER):
        async with factory() as session:
            document = _document(user)
            session.add(document)
            await session.flush()
            session.add(
                Chunk(
                    document_id=document.id,
                    content="secret",
                    page_number=1,
                    chunk_index=0,
                    embedding=[0.1] * 1536,
                )
            )
            session.add(IngestionJob(document_id=document.id, pdf_bytes=b"pdf"))
            session.add(ApiKey(user_id=user, name="k", prefix="dm_x", key_hash=f"hash-{user}"[:64]))
            await session.commit()
    return factory


def _document(user_id: uuid.UUID) -> Document:
    return Document(
        id=uuid.uuid4(),
        user_id=user_id,
        filename="a.pdf",
        file_size=1,
        page_count=1,
        status=DocumentStatus.ready,
    )


async def _seed(conn: AsyncConnection) -> None:
    """Plain SQL, for schemas older than the models."""
    document = uuid.uuid4()
    await conn.execute(
        text(
            "INSERT INTO documents (id, user_id, filename, file_size, page_count, status) "
            "VALUES (:id, :user, 'a.pdf', 1, 1, 'ready')"
        ),
        {"id": document, "user": USER},
    )
    await conn.execute(
        text(
            "INSERT INTO chunks (id, document_id, content, page_number, chunk_index, embedding) "
            "VALUES (:id, :document, 'secret', 1, 0, array_fill(0.1, ARRAY[1536])::vector)"
        ),
        {"id": uuid.uuid4(), "document": document},
    )
    await conn.execute(
        text(
            "INSERT INTO ingestion_jobs (id, document_id, pdf_bytes) VALUES (:id, :document, 'x')"
        ),
        {"id": uuid.uuid4(), "document": document},
    )


async def _become(conn: AsyncConnection, role: str) -> None:
    await conn.execute(text(f"GRANT ALL ON ALL TABLES IN SCHEMA public TO {role}"))
    await conn.execute(text(f"SET LOCAL ROLE {role}"))


async def _counts(conn: AsyncConnection) -> list[int]:
    return [(await conn.execute(text(f"SELECT count(*) FROM {t}"))).scalar_one() for t in TABLES]


async def test_existing_rows_are_hidden_from_other_roles_but_not_from_the_app(
    empty_url: str, public_role: str
) -> None:
    alembic(empty_url, "upgrade", "0004")
    engine = create_async_engine(empty_url, poolclass=NullPool)
    async with engine.begin() as conn:
        await _seed(conn)

    alembic(empty_url, "upgrade", "head")

    async with engine.connect() as conn:
        assert await _counts(conn) == [1, 1, 1]
        await _become(conn, public_role)
        assert await _counts(conn) == [0, 0, 0]
        with pytest.raises(DBAPIError, match="row-level security"):
            await conn.execute(
                text(
                    "INSERT INTO documents "
                    "(id, user_id, filename, file_size, page_count, status) "
                    "VALUES (:id, :user, 'forged.pdf', 1, 1, 'ready')"
                ),
                {"id": uuid.uuid4(), "user": USER},
            )
    await engine.dispose()


async def test_every_public_table_has_row_level_security(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        rows = await conn.execute(
            text(
                "SELECT relname FROM pg_class JOIN pg_namespace n ON n.oid = relnamespace "
                "WHERE nspname = 'public' AND relkind IN ('r', 'p') AND NOT relrowsecurity"
            )
        )
        assert rows.scalars().all() == []


async def test_migrations_can_be_undone_and_reapplied(empty_url: str, public_role: str) -> None:
    alembic(empty_url, "upgrade", "head")
    engine = create_async_engine(empty_url, poolclass=NullPool)
    async with engine.begin() as conn:
        await _seed(conn)

    alembic(empty_url, "downgrade", "0004")
    async with engine.connect() as conn:
        policies = await conn.execute(text("SELECT count(*) FROM pg_policies"))
        assert policies.scalar_one() == 0
        await _become(conn, public_role)
        assert await _counts(conn) == [1, 1, 1]

    alembic(empty_url, "upgrade", "head")
    await engine.dispose()


@pytest.mark.parametrize("model", SEEDED)
async def test_a_query_without_a_filter_sees_only_the_users_rows(
    factory: Factory, model: type[Document] | type[Chunk] | type[ApiKey]
) -> None:
    async with sessions_for(factory, USER)() as session:
        assert await session.scalar(select(func.count()).select_from(model)) == 1
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(model)) == 2


async def test_rows_belong_to_the_right_user(factory: Factory) -> None:
    async with sessions_for(factory, OTHER)() as session:
        assert (await session.scalars(select(Document.user_id))).all() == [OTHER]


async def test_writes_without_a_filter_touch_only_the_users_rows(factory: Factory) -> None:
    async with sessions_for(factory, USER)() as session:
        await session.execute(update(ApiKey).values(name="mine"))
        await session.execute(delete(Document))
        await session.commit()

    async with factory() as session:
        assert (await session.scalars(select(Document.user_id))).all() == [OTHER]
        # The delete cascades to the user's chunks and jobs, and to nobody else's.
        assert await session.scalar(select(func.count()).select_from(Chunk)) == 1
        assert await session.scalar(select(func.count()).select_from(IngestionJob)) == 1
        names = dict((await session.execute(select(ApiKey.user_id, ApiKey.name))).tuples().all())
        assert names == {USER: "mine", OTHER: "k"}


async def test_a_row_cannot_be_created_for_someone_else(factory: Factory) -> None:
    async with sessions_for(factory, USER)() as session:
        session.add(_document(OTHER))
        with pytest.raises(DBAPIError, match="row-level security"):
            await session.commit()
    async with factory() as session:
        theirs = await session.scalar(select(Document.id).where(Document.user_id == OTHER))
        assert theirs is not None
        await session.execute(delete(IngestionJob))
        await session.commit()
    async with sessions_for(factory, USER)() as session:
        session.add(IngestionJob(document_id=theirs, pdf_bytes=b"x"))
        with pytest.raises(DBAPIError, match="row-level security"):
            await session.commit()


async def test_a_row_cannot_be_given_to_someone_else(factory: Factory) -> None:
    async with sessions_for(factory, USER)() as session:
        with pytest.raises(DBAPIError, match="row-level security|permission denied"):
            await session.execute(update(ApiKey).values(user_id=OTHER))


async def test_uploading_queues_a_job_the_worker_can_claim(factory: Factory) -> None:
    async with factory() as session:
        await session.execute(delete(IngestionJob))
        await session.commit()
    document = _document(USER)
    async with sessions_for(factory, USER)() as session:
        session.add(document)
        session.add(IngestionJob(document_id=document.id, pdf_bytes=b"new"))
        await session.commit()
        await session.refresh(document)

    queue = JobQueue(factory, lease_seconds=60)
    job = await queue.claim("worker")
    assert job is not None and job.document_id == document.id
    assert await queue.load_pdf(job.id) == b"new"


async def test_stored_files_are_unreadable_from_a_request(factory: Factory) -> None:
    async with sessions_for(factory, USER)() as session:
        with pytest.raises(DBAPIError, match="permission denied"):
            await session.execute(select(IngestionJob.pdf_bytes))


async def test_every_transaction_of_a_session_is_scoped(factory: Factory) -> None:
    async with sessions_for(factory, USER)() as session:
        for end in (session.commit, session.rollback):
            assert (await session.scalars(select(Document.user_id))).all() == [USER]
            await end()
        assert (await session.scalars(select(Document.user_id))).all() == [USER]


async def test_the_scope_does_not_leak_through_a_shared_connection(migrated_url: str) -> None:
    engine = create_async_engine(migrated_url, pool_size=1, max_overflow=0)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    who = text("SELECT current_user, current_setting('app.user_id', true)")
    try:
        async with sessions_for(factory, USER)() as session:
            assert (await session.execute(who)).one() == (APP_ROLE, str(USER))
        async with factory() as session:
            role, user = (await session.execute(who)).one()
            assert role != APP_ROLE
            assert not user
        async with sessions_for(factory, OTHER)() as session:
            assert (await session.execute(who)).one() == (APP_ROLE, str(OTHER))
    finally:
        await engine.dispose()


async def test_the_role_without_a_user_sees_nothing(engine: AsyncEngine, factory: Factory) -> None:
    async with engine.connect() as conn:
        await conn.execute(text(f"SET LOCAL ROLE {APP_ROLE}"))
        for table in ("documents", "chunks", "api_keys"):
            assert (await conn.execute(text(f"SELECT count(*) FROM {table}"))).scalar_one() == 0
        with pytest.raises(DBAPIError, match="permission denied"):
            await conn.execute(text("SELECT * FROM alembic_version"))


async def test_the_role_has_no_special_powers(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT rolcanlogin, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb "
                    "FROM pg_roles WHERE rolname = :role"
                ),
                {"role": APP_ROLE},
            )
        ).one()
    assert tuple(row) == (False, False, False, False, False)
