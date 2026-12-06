"""Each external service's application in authentik (decided 2026-12-06): authentik signs a
client-credentials token with the issuer of the service's own application and sets
aud = azp = its client id, so the issuer a service's tokens must carry is kept per client.

Existing clients get none and are refused until the admin sets it.

Revision ID: 0020
Revises: 0019
"""

from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE clients ADD COLUMN authentik_application TEXT")


def downgrade() -> None:
    op.execute("ALTER TABLE clients DROP COLUMN authentik_application")
