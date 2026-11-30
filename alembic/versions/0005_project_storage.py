"""When a project's storage exists (roadmap 7.1): its key in OpenBao and its encrypted folder,
under its quota, made by the storage-gateway. NULL until the worker has made both, so a project
that authentik just created is retried until it has them.

Revision ID: 0005
Revises: 0004
"""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE projects ADD COLUMN storage_ready_at TIMESTAMPTZ")
    op.execute(
        "CREATE INDEX projects_storage_pending ON projects (created_at) WHERE storage_ready_at IS NULL"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS projects_storage_pending")
    op.execute("ALTER TABLE projects DROP COLUMN IF EXISTS storage_ready_at")
