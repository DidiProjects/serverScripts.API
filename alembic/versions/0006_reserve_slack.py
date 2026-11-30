"""The cores scheduling always leaves free (docs/ARQUITETURA.md, section 8.1): 4 of the node's, so
a reservation never takes the last ones that asap sessions and preparations need.

Revision ID: 0006
Revises: 0005
"""

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "INSERT INTO admin_settings (key, value) VALUES ('schedule.reserve_slack', '{\"cpus\": 4}'::jsonb) "
        "ON CONFLICT (key) DO NOTHING"
    )


def downgrade() -> None:
    op.execute("DELETE FROM admin_settings WHERE key = 'schedule.reserve_slack'")
