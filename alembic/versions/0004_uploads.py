"""Uploads in progress (roadmap 2.2, tus 1.0). No file name: the destination lives with the
upload inside the project (the storage-gateway's .uploads/<id>.meta); here only who, where,
how big and its path hash, for the audit.

Revision ID: 0004
Revises: 0003
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE uploads (
            id          UUID PRIMARY KEY,
            project_id  UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            person_id   UUID NOT NULL REFERENCES people(id),
            length      BIGINT NOT NULL CHECK (length >= 0),
            path_hash   TEXT NOT NULL CHECK (path_hash ~ '^[0-9a-f]{64}$'),
            created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
            expires_at  TIMESTAMPTZ NOT NULL
        )""")
    op.execute("CREATE INDEX uploads_expires ON uploads (expires_at)")
    op.execute("""
        DO $$ BEGIN
          IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'scripts_app') THEN
            GRANT SELECT, INSERT, UPDATE, DELETE ON uploads TO scripts_app;
          END IF;
        END $$""")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS uploads")
