"""per-user policies for API requests

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-29
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROLE = "documind_app"
_USER = "user_id = (SELECT NULLIF(current_setting('app.user_id', true), '')::uuid)"
# Goes through the documents policy; spelled out again so it stands on its own.
_OWN_DOCUMENT = f"document_id IN (SELECT d.id FROM documents d WHERE d.{_USER})"


def upgrade() -> None:
    # Roles belong to the whole server, so another database may have made it already.
    op.execute(
        f"""
        DO $$ BEGIN
            IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{ROLE}') THEN
                CREATE ROLE {ROLE} NOLOGIN;
            END IF;
        END $$
        """
    )
    # Lets the app's own role switch to it.
    op.execute(f"GRANT {ROLE} TO CURRENT_USER")

    op.execute(f"GRANT USAGE ON SCHEMA public TO {ROLE}")
    # Supabase may keep pgvector in its own schema.
    op.execute(
        f"""
        DO $$ DECLARE s text; BEGIN
            SELECT nspname INTO STRICT s FROM pg_extension e
            JOIN pg_namespace n ON n.oid = e.extnamespace WHERE extname = 'vector';
            EXECUTE format('GRANT USAGE ON SCHEMA %I TO {ROLE}', s);
        END $$
        """
    )
    op.execute(f"GRANT SELECT, INSERT, DELETE ON documents TO {ROLE}")
    op.execute(f"GRANT SELECT ON chunks TO {ROLE}")
    # Requests queue jobs but never read the stored files; only the worker does.
    op.execute(
        f"GRANT INSERT, SELECT (id, document_id, status, attempts, next_run_at, created_at, "
        f"updated_at) ON ingestion_jobs TO {ROLE}"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON api_keys TO {ROLE}")

    for table, condition in (
        ("documents", _USER),
        ("chunks", _OWN_DOCUMENT),
        ("ingestion_jobs", _OWN_DOCUMENT),
        ("api_keys", _USER),
    ):
        op.execute(
            f"CREATE POLICY app_own_rows ON {table} TO {ROLE} "
            f"USING ({condition}) WITH CHECK ({condition})"
        )


def downgrade() -> None:
    for table in ("documents", "chunks", "ingestion_jobs", "api_keys"):
        op.execute(f"DROP POLICY app_own_rows ON {table}")
        op.execute(f"REVOKE ALL ON {table} FROM {ROLE}")
    # A table-level REVOKE also removes column privileges. The role itself stays: another
    # database on this server may use it.
    op.execute(f"REVOKE USAGE ON SCHEMA public FROM {ROLE}")
