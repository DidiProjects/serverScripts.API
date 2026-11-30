"""Webhooks to external services (roadmap 8.3): what is to be sent and its attempts, and which
reservations already announced their start.

Revision ID: 0016
Revises: 0015
"""

from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE webhook_deliveries (
            id           BIGSERIAL PRIMARY KEY,
            client_id    UUID NOT NULL REFERENCES clients(id),
            url          TEXT NOT NULL,
            event        TEXT NOT NULL,
            payload      JSONB NOT NULL,
            attempts     SMALLINT NOT NULL DEFAULT 0,
            next_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
            delivered_at TIMESTAMPTZ,
            created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    op.execute(
        "CREATE INDEX webhook_deliveries_due ON webhook_deliveries (next_at) WHERE delivered_at IS NULL"
    )
    op.execute("ALTER TABLE reservations ADD COLUMN started_notified_at TIMESTAMPTZ")
    op.execute("""
        DO $$ BEGIN
          IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'scripts_app') THEN
            GRANT SELECT, INSERT, UPDATE, DELETE ON webhook_deliveries TO scripts_app;
            GRANT USAGE ON SEQUENCE webhook_deliveries_id_seq TO scripts_app;
          END IF;
        END $$""")


def downgrade() -> None:
    op.execute("ALTER TABLE reservations DROP COLUMN IF EXISTS started_notified_at")
    op.execute("DROP TABLE IF EXISTS webhook_deliveries")
