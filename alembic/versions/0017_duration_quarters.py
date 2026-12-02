"""Session durations in quarters of an hour: the portal types hh:mm and the API takes ISO 8601
durations in steps of 15 minutes (INFRA docs/plano/UX-SERVIDOR.md, 3.1), which tenths of an
hour could not hold (3 h 15 min is 3.25).

Revision ID: 0017
Revises: 0016
"""

from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE sessions ALTER COLUMN hours TYPE NUMERIC(5, 2)")


def downgrade() -> None:
    op.execute("ALTER TABLE sessions ALTER COLUMN hours TYPE NUMERIC(4, 1) USING round(hours, 1)")
