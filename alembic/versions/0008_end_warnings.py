"""Which end warning a session last got (roadmap 5.1): 30 or 5 minutes, so the worker sends each
once; extending clears it, so the new end is warned again.

Revision ID: 0008
Revises: 0007
"""

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE sessions ADD COLUMN end_warned SMALLINT")


def downgrade() -> None:
    op.execute("ALTER TABLE sessions DROP COLUMN IF EXISTS end_warned")
