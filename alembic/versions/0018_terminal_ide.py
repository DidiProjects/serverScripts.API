"""The terminal session (INFRA docs/plano/UX-SERVIDOR.md, 4.1): `terminal` joins the IDEs a
session can open.

Revision ID: 0018
Revises: 0017
"""

from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE sessions DROP CONSTRAINT sessions_ide_check")
    op.execute(
        "ALTER TABLE sessions ADD CONSTRAINT sessions_ide_check "
        "CHECK (ide IN ('rstudio', 'jupyter', 'vscode', 'terminal'))"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE sessions DROP CONSTRAINT sessions_ide_check")
    op.execute(
        "ALTER TABLE sessions ADD CONSTRAINT sessions_ide_check "
        "CHECK (ide IN ('rstudio', 'jupyter', 'vscode'))"
    )
