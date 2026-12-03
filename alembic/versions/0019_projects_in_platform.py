"""Projects made in the platform (decided 2026-12-03): a person creates a project and invites others
by e-mail; authentik keeps only a technical mirror group, exec-proj-<slug>, which the API writes
for the node's sssd.

- projects.authentik_group: the mirror group's pk in authentik.
- A slug is unique among projects not closed: once closed (files, key and group gone), the name
  can be used again.
- people.authentik_pk: the person's user in authentik, to keep the mirror group's members.
- project_invitations, to an e-mail (a link; only the token's sha256 is kept) or to a username
  (answered in the platform, no link); one use, until accepted, declined, revoked or expired.
- admin_settings project.max_per_person: projects a person may be a member of.

Revision ID: 0019
Revises: 0018
"""

from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE projects ADD COLUMN authentik_group TEXT")
    op.execute("ALTER TABLE projects DROP CONSTRAINT projects_slug_key")
    op.execute("CREATE UNIQUE INDEX projects_slug_open ON projects (slug) WHERE state <> 'closed'")
    op.execute("ALTER TABLE people ADD COLUMN authentik_pk INTEGER UNIQUE")
    op.execute("""
        CREATE TABLE project_invitations (
            id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            project_id   UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            email        TEXT CHECK (email = lower(email)),
            username     TEXT,
            token_hash   TEXT UNIQUE,
            invited_by   UUID REFERENCES people(id),
            created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
            expires_at   TIMESTAMPTZ NOT NULL,
            accepted_at  TIMESTAMPTZ,
            accepted_by  UUID REFERENCES people(id),
            revoked_at   TIMESTAMPTZ,
            declined_at  TIMESTAMPTZ,
            -- One of them, and a link (token) only for an e-mail.
            CHECK ((email IS NULL) <> (username IS NULL)),
            CHECK ((token_hash IS NULL) = (email IS NULL))
        )
    """)
    op.execute("CREATE INDEX project_invitations_username ON project_invitations (username)")
    op.execute("CREATE INDEX project_invitations_project ON project_invitations (project_id)")
    op.execute(
        "INSERT INTO admin_settings (key, value) VALUES ('project.max_per_person', '3'::jsonb) "
        "ON CONFLICT (key) DO NOTHING"
    )
    op.execute("""
        DO $$ BEGIN
          IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'scripts_app') THEN
            GRANT SELECT, INSERT, UPDATE, DELETE ON project_invitations TO scripts_app;
          END IF;
        END $$""")


def downgrade() -> None:
    op.execute("DELETE FROM admin_settings WHERE key = 'project.max_per_person'")
    op.execute("DROP TABLE IF EXISTS project_invitations")
    op.execute("ALTER TABLE people DROP COLUMN IF EXISTS authentik_pk")
    op.execute("DROP INDEX IF EXISTS projects_slug_open")
    op.execute("ALTER TABLE projects ADD CONSTRAINT projects_slug_key UNIQUE (slug)")
    op.execute("ALTER TABLE projects DROP COLUMN IF EXISTS authentik_group")
