"""AI batches (roadmap 8.2): what each service asked, its state, items done, AI time used and
preemptions (docs/DADOS.md). run_started_at is when the current run of the job began, so the AI
time adds up across requeues. Items and responses live in files (integrations/llm_files.py).

Revision ID: 0015
Revises: 0014
"""

from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE llm_batches (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            client_id       UUID NOT NULL REFERENCES clients(id),
            state           TEXT NOT NULL CHECK (state IN ('queued', 'running', 'preempted', 'done',
                                                           'timed_out', 'cancelled', 'failed')),
            items_total     INTEGER NOT NULL,
            items_done      INTEGER NOT NULL DEFAULT 0,
            max_ai_minutes  SMALLINT NOT NULL,
            ai_seconds_used INTEGER NOT NULL DEFAULT 0,
            preemptions     SMALLINT NOT NULL DEFAULT 0,
            slurm_job_id    BIGINT,
            run_started_at  TIMESTAMPTZ,
            callback_url    TEXT,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
            finished_at     TIMESTAMPTZ
        )
    """)
    op.execute("""
        DO $$ BEGIN
          IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'scripts_app') THEN
            GRANT SELECT, INSERT, UPDATE ON llm_batches TO scripts_app;
          END IF;
        END $$""")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS llm_batches")
