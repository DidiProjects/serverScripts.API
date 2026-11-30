"""Signed webhooks to external services (roadmap 8.3, API.md section 5): batch.finished and
reservation.started. Each is stored first (webhook_deliveries, in the transaction of what caused
it) and sent by the worker, so a service that is down gets it later: up to MAX_ATTEMPTS, waiting
1, 2, 4... minutes (at most an hour). The body is signed with the service's callback secret
(OpenBao kv/clients/<id>): X-Signature: sha256=<HMAC of the raw body>. Only https URLs."""

import hashlib
import hmac
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text

from app.core.logging import get_logger
from app.integrations.openbao.client import KeyStore, KeyStoreError
from app.integrations.webhook_sender import Sender

log = get_logger(__name__)
MAX_ATTEMPTS = 8


def signature(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


async def enqueue(db, client_id: uuid.UUID, url: str | None, event: str, data: dict[str, Any]) -> bool:
    """Stores a webhook in the caller's transaction; nothing without an https URL."""
    if not url or not url.startswith("https://"):
        return False
    await db.execute(
        text(
            "INSERT INTO webhook_deliveries (client_id, url, event, payload) "
            "VALUES (:client, :url, :event, CAST(:payload AS jsonb))"
        ),
        {"client": client_id, "url": url, "event": event, "payload": json.dumps(data, default=str)},
    )
    return True


async def started_reservations(db, now: datetime) -> int:
    """reservation.started for the reservations whose period began, once each."""
    rows = await db.execute(
        text(
            "UPDATE reservations r SET started_notified_at = :now FROM clients c "
            "WHERE c.id = r.client_id AND r.kind = 'client' AND r.state = 'active' "
            "AND lower(r.period) <= :now AND r.started_notified_at IS NULL "
            "RETURNING r.id, r.client_id, c.callback_url, r.cpus, upper(r.period) AS until"
        ),
        {"now": now},
    )
    queued = 0
    for reservation_id, client_id, url, cpus, until in rows.tuples().all():
        data = {"reservation_id": str(reservation_id), "cpus": cpus, "until": until.isoformat()}
        queued += await enqueue(db, client_id, url, "reservation.started", data)
    await db.commit()
    return queued


async def deliver(db, sender: Sender, secrets: KeyStore, now: datetime | None = None) -> int:
    """Sends the webhooks due; returns how many were delivered."""
    now = now or datetime.now(UTC)
    due = await db.execute(
        text(
            "SELECT id, client_id, url, event, payload, attempts FROM webhook_deliveries "
            "WHERE delivered_at IS NULL AND attempts < :most AND next_at <= :now ORDER BY id LIMIT 50"
        ),
        {"most": MAX_ATTEMPTS, "now": now},
    )
    delivered = 0
    for delivery_id, client_id, url, event, payload, attempts in due.tuples().all():
        body = json.dumps(
            {"id": delivery_id, "event": event, "at": now.isoformat(), "data": payload}, separators=(",", ":")
        ).encode()
        try:
            secret = await secrets.get(str(client_id))
        except KeyStoreError as error:
            log.error("webhook secret not read", extra={"error_type": type(error).__name__})
            break
        status = 0
        if secret:
            status = await sender.post(
                url,
                body,
                {
                    "Content-Type": "application/json",
                    "X-Event": event,
                    "X-Signature": signature(secret, body),
                },
            )
        if 200 <= status < 300:
            await db.execute(
                text(
                    "UPDATE webhook_deliveries SET delivered_at = :now, attempts = attempts + 1 "
                    "WHERE id = :id"
                ),
                {"now": now, "id": delivery_id},
            )
            delivered += 1
        else:
            wait = min(timedelta(minutes=2**attempts), timedelta(hours=1))
            await db.execute(
                text("UPDATE webhook_deliveries SET attempts = attempts + 1, next_at = :next WHERE id = :id"),
                {"next": now + wait, "id": delivery_id},
            )
            log.warning(
                "webhook not delivered", extra={"event": event, "status": status, "attempt": attempts + 1}
            )
    await db.commit()
    return delivered
