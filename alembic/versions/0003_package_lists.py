"""Package lists: the admin's default per runtime (project_id NULL) and each project's own (roadmap
3.5, decision 12.9). The defaults start empty: the admin sets them before sessions open.

Revision ID: 0003
Revises: 0002
"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE package_lists (
            id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            project_id  UUID REFERENCES projects(id) ON DELETE CASCADE,
            runtime     TEXT NOT NULL CHECK (runtime IN ('r', 'python', 'node')),
            packages    JSONB NOT NULL CHECK (jsonb_typeof(packages) = 'array'),
            updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_by  UUID REFERENCES people(id),
            UNIQUE NULLS NOT DISTINCT (project_id, runtime)
        )""")
    op.execute("""
        DO $$ BEGIN
          IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'scripts_app') THEN
            GRANT SELECT, INSERT, UPDATE, DELETE ON package_lists TO scripts_app;
          END IF;
        END $$""")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS package_lists")
