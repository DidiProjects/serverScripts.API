"""The admin's screens follow the server live, and a service's options are ordered by the admin.

- admin.queue_changed: every change that moves what the admin's server, queue and history show
  (a session, service session, reservation or AI batch created, or its state, period or estimate
  changed) writes one event for the admin to events_outbox and announces it, as Notifier does.
  A trigger, not the code: these rows change in many places (requests, the worker's rounds), and a
  missed one would leave a screen stale until F5. Progress counters (items_done, last activity) do
  not fire it.
- service_images.preference is the option's place in its service's order (1 is tried first), set
  by the admin's reordering: no longer capped at 9.

Revision ID: 0022
Revises: 0021
"""

from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None

# The columns whose change the admin sees, per table.
WATCHED = {
    "sessions": ("state", "expected_start", "ends_at", "cpus"),
    "service_sessions": ("state", "expected_start_at"),
    "reservations": ("state", "period"),
    "llm_batches": ("state",),
}


def upgrade() -> None:
    op.execute("""
        CREATE FUNCTION admin_queue_changed() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            event_id BIGINT;
        BEGIN
            INSERT INTO events_outbox (audience, type, payload)
            VALUES ('{"admin": true}'::jsonb, 'admin.queue_changed',
                    jsonb_build_object('what', TG_TABLE_NAME))
            RETURNING id INTO event_id;
            PERFORM pg_notify('scripts_events', event_id::text);
            RETURN NULL;
        END $$""")
    for table, columns in WATCHED.items():
        changed = " OR ".join(f"OLD.{column} IS DISTINCT FROM NEW.{column}" for column in columns)
        op.execute(
            f"CREATE TRIGGER {table}_admin_created AFTER INSERT ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION admin_queue_changed()"
        )
        op.execute(
            f"CREATE TRIGGER {table}_admin_changed AFTER UPDATE ON {table} "
            f"FOR EACH ROW WHEN ({changed}) EXECUTE FUNCTION admin_queue_changed()"
        )
    op.execute("ALTER TABLE service_images DROP CONSTRAINT service_images_preference_check")
    op.execute(
        "ALTER TABLE service_images ADD CONSTRAINT service_images_preference_check CHECK (preference > 0)"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE service_images DROP CONSTRAINT service_images_preference_check")
    op.execute(
        "ALTER TABLE service_images ADD CONSTRAINT service_images_preference_check "
        "CHECK (preference BETWEEN 1 AND 9) NOT VALID"
    )
    for table in WATCHED:
        op.execute(f"DROP TRIGGER IF EXISTS {table}_admin_changed ON {table}")
        op.execute(f"DROP TRIGGER IF EXISTS {table}_admin_created ON {table}")
    op.execute("DROP FUNCTION IF EXISTS admin_queue_changed()")
