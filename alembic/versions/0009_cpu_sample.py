"""The last CPU sample of a ready session's job (roadmap 5.2), so the next one tells how much it
used in between.

Revision ID: 0009
Revises: 0008
"""

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE sessions ADD COLUMN cpu_seconds DOUBLE PRECISION")
    op.execute("ALTER TABLE sessions ADD COLUMN cpu_sampled_at TIMESTAMPTZ")


def downgrade() -> None:
    op.execute("ALTER TABLE sessions DROP COLUMN IF EXISTS cpu_sampled_at")
    op.execute("ALTER TABLE sessions DROP COLUMN IF EXISTS cpu_seconds")
