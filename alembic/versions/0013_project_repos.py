"""Repositories linked to a project (roadmap 7.4): the source of truth the git-gateway's links are
reapplied from.

Revision ID: 0013
Revises: 0012
"""

from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE project_repos (
            id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            project_id  UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            url         TEXT NOT NULL,
            mode        TEXT NOT NULL CHECK (mode IN ('read', 'read_write')),
            created_by  UUID REFERENCES people(id),
            created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (project_id, url)
        )
    """)
    op.execute("""
        DO $$ BEGIN
          IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'scripts_app') THEN
            GRANT SELECT, INSERT, UPDATE, DELETE ON project_repos TO scripts_app;
          END IF;
        END $$""")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS project_repos")
