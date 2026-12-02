"""Sessions, with the project lock as an exclusion constraint (roadmap 3.1).

One live session per project at any instant (decision 12.12) is the database's rule, not code's:
EXCLUDE USING gist on (project_id, period) for every state but ended and cancelled. `internet` is
what the project allowed when the session was asked for (decision 12.24), kept with the session.

Revision ID: 0002
Revises: 0001
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE sessions (
            id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            project_id        UUID NOT NULL REFERENCES projects(id),
            person_id         UUID NOT NULL REFERENCES people(id),
            ide               TEXT NOT NULL CHECK (ide IN ('rstudio', 'jupyter', 'vscode')),
            cpus              SMALLINT NOT NULL CHECK (cpus > 0),
            memory_mb         INTEGER NOT NULL CHECK (memory_mb > 0),
            hours             NUMERIC(4,1) NOT NULL CHECK (hours > 0),
            mode              TEXT NOT NULL CHECK (mode IN ('scheduled', 'asap')),
            internet          BOOLEAN NOT NULL DEFAULT false,
            state             TEXT NOT NULL CHECK (state IN ('scheduled', 'preparing', 'queued', 'starting',
                                                             'ready', 'ending', 'ended', 'cancelled')),
            period            TSTZRANGE NOT NULL,
            expected_start    TIMESTAMPTZ,
            started_at        TIMESTAMPTZ,
            ends_at           TIMESTAMPTZ,
            ended_at          TIMESTAMPTZ,
            end_reason        TEXT CHECK (end_reason IN ('time_limit', 'user', 'idle', 'admin', 'failed',
                                                         'project_closed')),
            slurm_job_id      BIGINT,
            slurm_reservation TEXT,
            hub_server        TEXT,
            packages          JSONB NOT NULL,
            prep_job_id       BIGINT,
            prep_state        TEXT CHECK (prep_state IN ('pending', 'running', 'done', 'partial', 'failed')),
            prep_failed       JSONB,
            idle_minutes      SMALLINT NOT NULL DEFAULT 0,
            idle_warned_at    TIMESTAMPTZ,
            usage_max_mem_mb  INTEGER,
            usage_avg_cpus    NUMERIC(5,2),
            created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
            CHECK (state <> 'ended' OR ended_at IS NOT NULL),
            -- ending already carries the reason it was asked for.
            CHECK (state <> 'ended' OR end_reason IS NOT NULL),
            CHECK (end_reason IS NULL OR state IN ('ending', 'ended')),
            CONSTRAINT sessions_project_lock
              EXCLUDE USING gist (project_id WITH =, period WITH &&)
              WHERE (state NOT IN ('ended', 'cancelled'))
        )""")
    op.execute(
        "CREATE INDEX sessions_person_active ON sessions (person_id) "
        "WHERE state NOT IN ('ended', 'cancelled')"
    )
    op.execute("CREATE INDEX sessions_state ON sessions (state)")
    op.execute(
        "CREATE UNIQUE INDEX sessions_slurm_job ON sessions (slurm_job_id) WHERE slurm_job_id IS NOT NULL"
    )
    op.execute("""
        DO $$ BEGIN
          IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'scripts_app') THEN
            GRANT SELECT, INSERT, UPDATE, DELETE ON sessions TO scripts_app;
          END IF;
        END $$""")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS sessions")
