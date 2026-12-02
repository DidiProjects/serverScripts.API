"""When a project's retention warning went out (roadmap 7.3): one per expiry date; a session that
pushes the date clears it.

Revision ID: 0012
Revises: 0011
"""

from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE projects ADD COLUMN retention_warned_at TIMESTAMPTZ")


def downgrade() -> None:
    op.execute("ALTER TABLE projects DROP COLUMN IF EXISTS retention_warned_at")
