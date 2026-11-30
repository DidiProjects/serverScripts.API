"""External services and their reservations (roadmap 8.1), as docs/DADOS.md describes them.

Revision ID: 0014
Revises: 0013
"""

from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE clients (
            id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            authentik_client_id   TEXT UNIQUE NOT NULL,
            name                  TEXT NOT NULL,
            slurm_account         TEXT NOT NULL,
            class                 TEXT NOT NULL DEFAULT 'normal' CHECK (class IN ('normal', 'fundo')),
            weekly_hours          NUMERIC(5,1),
            max_reservation_cpus  SMALLINT,
            llm_minutes_per_batch SMALLINT,
            callback_url          TEXT,
            callback_secret_ref   TEXT,
            state                 TEXT NOT NULL DEFAULT 'active' CHECK (state IN ('active', 'suspended'))
        )
    """)
    op.execute("""
        CREATE TABLE reservations (
            id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            client_id         UUID REFERENCES clients(id),
            kind              TEXT NOT NULL CHECK (kind IN ('client', 'ai_window')),
            period            TSTZRANGE NOT NULL,
            cpus              SMALLINT NOT NULL,
            memory_mb         INTEGER NOT NULL,
            slurm_reservation TEXT NOT NULL,
            state             TEXT NOT NULL CHECK (state IN ('active', 'cancelled', 'done')),
            created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        DO $$ BEGIN
          IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'scripts_app') THEN
            GRANT SELECT, INSERT, UPDATE ON clients, reservations TO scripts_app;
          END IF;
        END $$""")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS reservations")
    op.execute("DROP TABLE IF EXISTS clients")
