"""What people are told (ARQUITETURA, sections 6 and 7): events for the live streams, written to
events_outbox and announced with NOTIFY so every API replica can deliver them, and e-mails. A
failed e-mail is logged and never fails the work that caused it. Neither carries file names."""

import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.integrations.mail.port import Mailer

log = get_logger(__name__)
CHANNEL = "scripts_events"


class Notifier:
    def __init__(self, db: AsyncSession, mailer: Mailer) -> None:
        self.db = db
        self.mailer = mailer

    async def event(self, audience: dict[str, Any], kind: str, payload: dict[str, Any]) -> None:
        """Stored and announced in the caller's transaction: no event for work that rolls back."""
        event_id = await self.db.scalar(
            text(
                "INSERT INTO events_outbox (audience, type, payload) "
                "VALUES (CAST(:audience AS jsonb), :type, CAST(:payload AS jsonb)) RETURNING id"
            ),
            {"audience": json.dumps(audience), "type": kind, "payload": json.dumps(payload, default=str)},
        )
        await self.db.execute(
            text("SELECT pg_notify(:channel, :id)"), {"channel": CHANNEL, "id": str(event_id)}
        )

    async def email(self, to: str | None, subject: str, body: str) -> bool:
        if not to:
            return False
        try:
            await self.mailer.send(to, subject, body)
        except Exception as error:
            log.error("mail not sent", extra={"subject": subject, "error_type": type(error).__name__})
            return False
        return True
