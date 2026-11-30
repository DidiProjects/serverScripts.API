"""What leaves the sessions (roadmap 6.5): egress-log's and git-gateway's records, and the alerts
already raised, one per session and day (docs/DADOS.md).

Revision ID: 0011
Revises: 0010
"""

from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE egress_events (
            id           BIGSERIAL PRIMARY KEY,
            at           TIMESTAMPTZ NOT NULL,
            session_id   UUID REFERENCES sessions(id),
            source       TEXT NOT NULL CHECK (source IN ('pkg', 'git', 'proxy')),
            destination  TEXT NOT NULL,
            method       TEXT,
            bytes_out    BIGINT NOT NULL DEFAULT 0,
            bytes_in     BIGINT NOT NULL DEFAULT 0,
            files        INTEGER,
            commits      INTEGER,
            decision     TEXT NOT NULL CHECK (decision IN ('allowed', 'blocked')),
            block_reason TEXT
        )
    """)
    op.execute("CREATE INDEX egress_events_session_day ON egress_events (session_id, at)")
    op.execute("""
        CREATE TABLE egress_alerts (
            session_id UUID NOT NULL REFERENCES sessions(id),
            day        DATE NOT NULL,
            bytes_out  BIGINT NOT NULL,
            at         TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (session_id, day)
        )
    """)
    # DELETE for the retention (1 year, docs/DADOS.md); no UPDATE: records are not rewritten.
    op.execute("""
        DO $$ BEGIN
          IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'scripts_app') THEN
            GRANT SELECT, INSERT, DELETE ON egress_events, egress_alerts TO scripts_app;
            GRANT USAGE ON SEQUENCE egress_events_id_seq TO scripts_app;
          END IF;
        END $$""")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS egress_alerts")
    op.execute("DROP TABLE IF EXISTS egress_events")
