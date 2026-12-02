"""People, projects, members, admin settings, audit and the events outbox (roadmap 0.4).

docs/DADOS.md, section 1. The app's role, scripts_app, may read and write everything except the
audit, where it may only read and insert (section 2): granted here when the role exists, which
the platform's database bootstrap creates; a database without it (a developer's) still migrates.

Revision ID: 0001
Revises:
"""

import json

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

TABLES = ("people", "projects", "project_members", "admin_settings", "audit_events", "events_outbox")

# docs/DADOS.md, section 4: decision 12.15 of the plan, sized for the first VM (12.20). Memory per
# core is not here: it comes from the platform (decision 12.22).
SETTINGS = {
    "session.cpus": {"min": 1, "max": 8, "default": 2},
    "session.hours": {"min": 1, "max": 12, "default": 4},
    "session.extend_step_hours": 1,
    "session.max_concurrent_per_person": 2,
    "schedule.weekly_hours_per_person": 40,
    "schedule.lead_minutes": {"min": 30, "max": 20160},
    "schedule.slot_minutes": 30,
    "schedule.asap_slack": {"cpus": 2},
    "idle.warn_minutes": 20,
    "idle.end_minutes": 30,
    "idle.cpu_threshold": 0.05,
    "prep.limits": {"cpus": 2, "minutes": 30},
    "estimate.notify_earlier_minutes": 30,
    "project.default_quota_bytes": 21474836480,
    "retention.days": 30,
    "retention.warn_days": 7,
    "egress.alert_bytes_per_day": 52428800,
}


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto")
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")
    op.execute("""
        CREATE TABLE people (
            id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            username      TEXT UNIQUE NOT NULL,
            display_name  TEXT,
            email         TEXT,
            uid           INTEGER UNIQUE NOT NULL,
            gid           INTEGER NOT NULL,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
            last_seen_at  TIMESTAMPTZ
        )""")
    op.execute("""
        CREATE TABLE projects (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            slug            TEXT UNIQUE NOT NULL CHECK (slug ~ '^[a-z0-9][a-z0-9-]{1,62}$'),
            name            TEXT NOT NULL,
            kind            TEXT NOT NULL CHECK (kind IN ('individual', 'team')),
            gid             INTEGER UNIQUE NOT NULL,
            class           TEXT NOT NULL DEFAULT 'normal' CHECK (class IN ('alta', 'normal')),
            class_until     TIMESTAMPTZ,
            quota_bytes     BIGINT NOT NULL DEFAULT 21474836480,
            internet_access BOOLEAN NOT NULL DEFAULT false,
            used_bytes      BIGINT NOT NULL DEFAULT 0,
            last_used_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
            expires_at      TIMESTAMPTZ NOT NULL,
            state           TEXT NOT NULL DEFAULT 'active' CHECK (state IN ('active', 'closing', 'closed')),
            created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
            closed_at       TIMESTAMPTZ,
            closed_by       UUID REFERENCES people(id),
            close_reason    TEXT CHECK (close_reason IN ('member', 'admin', 'retention'))
        )""")
    op.execute("""
        CREATE TABLE project_members (
            project_id  UUID REFERENCES projects(id) ON DELETE CASCADE,
            person_id   UUID REFERENCES people(id) ON DELETE CASCADE,
            synced_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (project_id, person_id)
        )""")
    op.execute("""
        CREATE TABLE admin_settings (
            key         TEXT PRIMARY KEY,
            value       JSONB NOT NULL,
            updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_by  UUID REFERENCES people(id)
        )""")
    op.execute("""
        CREATE TABLE audit_events (
            id          BIGSERIAL PRIMARY KEY,
            at          TIMESTAMPTZ NOT NULL DEFAULT now(),
            actor_kind  TEXT NOT NULL CHECK (actor_kind IN ('person', 'admin', 'client', 'platform')),
            actor_id    UUID,
            action      TEXT NOT NULL,
            project_id  UUID,
            target_kind TEXT,
            target_ref  TEXT,
            size_bytes  BIGINT,
            details     JSONB,
            ip          INET
        )""")
    op.execute("CREATE INDEX audit_events_project_at ON audit_events (project_id, at DESC)")
    op.execute("""
        CREATE TABLE events_outbox (
            id          BIGSERIAL PRIMARY KEY,
            at          TIMESTAMPTZ NOT NULL DEFAULT now(),
            audience    JSONB NOT NULL,
            type        TEXT NOT NULL,
            payload     JSONB NOT NULL
        )""")
    op.execute("CREATE INDEX events_outbox_at ON events_outbox (at)")

    insert = sa.text("INSERT INTO admin_settings (key, value) VALUES (:key, CAST(:value AS jsonb))")
    for key, value in SETTINGS.items():
        op.execute(insert.bindparams(key=key, value=json.dumps(value)))

    op.execute(f"""
        DO $$ BEGIN
          IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'scripts_app') THEN
            GRANT USAGE ON SCHEMA public TO scripts_app;
            GRANT SELECT, INSERT, UPDATE, DELETE ON {", ".join(t for t in TABLES if t != "audit_events")}
              TO scripts_app;
            GRANT SELECT, INSERT ON audit_events TO scripts_app;
            GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO scripts_app;
          END IF;
        END $$""")


def downgrade() -> None:
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE IF EXISTS {table}")
