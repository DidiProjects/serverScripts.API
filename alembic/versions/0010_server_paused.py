"""The admin's pause (roadmap 6.1): while true, new sessions are refused (503 server_paused) and the
session nodes are drained in Slurm.

Revision ID: 0010
Revises: 0009
"""

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "INSERT INTO admin_settings (key, value) VALUES ('server.paused', 'false'::jsonb) "
        "ON CONFLICT DO NOTHING"
    )


def downgrade() -> None:
    op.execute("DELETE FROM admin_settings WHERE key = 'server.paused'")
