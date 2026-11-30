"""The estimate a queued session's last "it moved earlier" e-mail was measured from (roadmap 4.4),
so an estimate that keeps moving a little at a time sends one e-mail per 30 minutes gained, not
one per change.

Revision ID: 0007
Revises: 0006
"""

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE sessions ADD COLUMN estimate_baseline TIMESTAMPTZ")


def downgrade() -> None:
    op.execute("ALTER TABLE sessions DROP COLUMN IF EXISTS estimate_baseline")
