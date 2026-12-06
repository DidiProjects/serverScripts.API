"""Service sessions (INFRA plan 5.10, roadmap 9): a registered service opens a session from an
image the admin registered for it and talks to it through the API.

- service_images: per client, the options of a named service in order of preference. Each is an
  image pinned by digest (the node runs /srv/exec/images/services/<digest>.sif), the models it
  mounts read-only and the resources it needs (GPUs and cores). Opening takes the first option
  whose GPUs are free now; one with no GPUs always fits and waits in the queue for its cores. One
  active option per (service, preference): a new one retires the one it replaces, and sessions
  running keep it.
- service_sessions: one job in partition svc. The port (21000-21999, the node's services range) is
  unique among sessions not ended: the database, not the code, keeps two from sharing it.

Revision ID: 0020
Revises: 0019
"""

from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE service_images (
            id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            client_id    UUID NOT NULL REFERENCES clients(id),
            name         TEXT NOT NULL CHECK (name ~ '^[a-z0-9][a-z0-9-]{0,62}$'),
            image_ref    TEXT NOT NULL
                CHECK (image_ref ~ '^ghcr\\.io/didiprojects/[a-z0-9][a-z0-9._-]*@sha256:[0-9a-f]{64}$'),
            digest       TEXT NOT NULL CHECK (digest ~ '^[0-9a-f]{64}$'),
            models       TEXT[] NOT NULL DEFAULT '{}',
            health_route TEXT NOT NULL DEFAULT '/health' CHECK (health_route ~ '^/[A-Za-z0-9/._-]*$'),
            preference   INTEGER NOT NULL DEFAULT 1 CHECK (preference BETWEEN 1 AND 9),
            gpus         INTEGER NOT NULL DEFAULT 0 CHECK (gpus BETWEEN 0 AND 8),
            cpus         INTEGER NOT NULL CHECK (cpus BETWEEN 1 AND 256),
            max_minutes  INTEGER NOT NULL CHECK (max_minutes BETWEEN 1 AND 720),
            idle_minutes INTEGER NOT NULL CHECK (idle_minutes > 0),
            state        TEXT NOT NULL DEFAULT 'active' CHECK (state IN ('active', 'retired')),
            created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    op.execute(
        "CREATE UNIQUE INDEX service_images_active ON service_images (client_id, name, preference)"
        " WHERE state = 'active'"
    )
    op.execute("""
        CREATE TABLE service_sessions (
            id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            client_id        UUID NOT NULL REFERENCES clients(id),
            image_id         UUID NOT NULL REFERENCES service_images(id),
            state            TEXT NOT NULL CHECK (state IN ('queued', 'starting', 'running', 'ended')),
            end_reason       TEXT CHECK (end_reason IN ('client', 'idle', 'period', 'failed', 'admin')),
            gpus             INTEGER NOT NULL DEFAULT 0,
            cpus             INTEGER NOT NULL,
            minutes          INTEGER NOT NULL,
            port             INTEGER NOT NULL CHECK (port BETWEEN 21000 AND 21999),
            slurm_job_id     BIGINT,
            expected_start_at TIMESTAMPTZ,
            created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
            started_at       TIMESTAMPTZ,
            ready_at         TIMESTAMPTZ,
            last_activity_at TIMESTAMPTZ,
            ended_at         TIMESTAMPTZ
        )
    """)
    op.execute("CREATE UNIQUE INDEX service_sessions_port ON service_sessions (port) WHERE state <> 'ended'")
    op.execute("""
        DO $$ BEGIN
          IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'scripts_app') THEN
            GRANT SELECT, INSERT, UPDATE ON service_images, service_sessions TO scripts_app;
          END IF;
        END $$""")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS service_sessions")
    op.execute("DROP TABLE IF EXISTS service_images")
