"""Signed webhooks (roadmap 8.3): batch.finished and reservation.started, stored and sent by the
worker with X-Signature, retried with a growing wait, only to https."""

import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import text

from app.integrations.webhook_sender import HttpSender
from app.services.audit import AuditService
from app.services.llm_batches import LlmBatches
from app.services.webhooks import deliver, started_reservations
from tests.conftest import ADMIN_GROUP, bearer
from tests.test_llm_batches import ITEMS, answer
from tests.test_reservations import period, register, service

ADMIN = {"username": "root", "groups": [ADMIN_GROUP], "mfa": True}


class FakeSender:
    def __init__(self, status=200):
        self.status = status
        self.sent: list[tuple[str, bytes, dict]] = []

    async def post(self, url, body, headers):
        self.sent.append((url, body, headers))
        return self.status


async def run_deliver(db_sessions, sender, secrets, at=None):
    async with db_sessions() as db:
        return await deliver(db, sender, secrets, at)


async def test_registering_gives_the_secret_once(client, fakes, project, services):
    created = await register(client, callback_url="https://svc.example.org/hooks")
    assert services.keys[created["id"]] == created["callback_secret"]
    [listed] = (await client.get("/v1/admin/clients", headers=bearer(**ADMIN))).json()
    assert "callback_secret" not in listed and listed["callback_url"] == "https://svc.example.org/hooks"
    plain = await client.put(
        f"/v1/admin/clients/{created['id']}", json={"callback_url": "http://x.org/h"}, headers=bearer(**ADMIN)
    )
    assert plain.status_code == 422


async def test_the_admin_changes_the_webhook_address(client, fakes, project, services, db_sessions):
    created = await register(client)
    url = "https://svc.example.org/internal/events"
    changed = await client.put(
        f"/v1/admin/clients/{created['id']}", json={"callback_url": url}, headers=bearer(**ADMIN)
    )
    assert changed.status_code == 200 and changed.json()["callback_url"] == url
    # The audit keeps that it changed, not the address: a URL looks like a path to its check.
    async with db_sessions() as db:
        details = await db.scalar(
            text("SELECT details FROM audit_events WHERE action = 'client.changed' ORDER BY at DESC LIMIT 1")
        )
    assert details == {"callback_url_changed": True}


async def test_a_finished_batch_is_announced_signed(client, fakes, project, files, services, db_sessions):
    _, slurm = fakes
    created = await register(client, callback_url="https://svc.example.org/hooks")
    batch = (
        await client.post(
            "/v1/llm/batches",
            json={"items": ITEMS, "callback_url": "https://svc.example.org/batch"},
            headers=service(),
        )
    ).json()
    [job_id] = slurm.jobs
    slurm.set_state(job_id, "COMPLETED")
    answer(files, batch["id"], "vaga-1")
    answer(files, batch["id"], "vaga-2")
    async with db_sessions() as db:
        await LlmBatches(db, slurm, files, AuditService(db), "scripts-llm", 8).follow()

    sender = FakeSender()
    assert await run_deliver(db_sessions, sender, services) == 1
    [(url, body, headers)] = sender.sent
    assert url == "https://svc.example.org/batch"  # the batch's own URL wins over the service's
    secret = created["callback_secret"].encode()
    assert headers["X-Signature"] == "sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest()
    payload = json.loads(body)
    assert (payload["event"], payload["data"]["batch_id"], payload["data"]["state"]) == (
        "batch.finished",
        batch["id"],
        "done",
    )
    assert await run_deliver(db_sessions, sender, services) == 0  # delivered once


async def test_reservation_started_and_retries(client, fakes, project, services, db_sessions):
    await register(client, callback_url="https://svc.example.org/hooks")
    start, end = period()
    await client.post(
        "/v1/reservations",
        json={"start": start.isoformat(), "end": end.isoformat(), "cpus": 2},
        headers=service(),
    )
    async with db_sessions() as db:
        assert await started_reservations(db, start - timedelta(minutes=1)) == 0
        assert await started_reservations(db, start + timedelta(minutes=1)) == 1
        assert await started_reservations(db, start + timedelta(minutes=2)) == 0

    down = FakeSender(status=503)
    t0 = datetime.now(UTC)
    assert await run_deliver(db_sessions, down, services, t0) == 0
    assert await run_deliver(db_sessions, down, services, t0 + timedelta(seconds=30)) == 0  # waits 1 min
    assert len(down.sent) == 1
    assert await run_deliver(db_sessions, down, services, t0 + timedelta(minutes=2)) == 0
    assert len(down.sent) == 2
    up = FakeSender()
    assert await run_deliver(db_sessions, up, services, t0 + timedelta(minutes=10)) == 1
    payload = json.loads(up.sent[0][1])
    assert (payload["event"], payload["data"]["cpus"]) == ("reservation.started", 2)
    async with db_sessions() as db:
        assert await db.scalar(text("SELECT attempts FROM webhook_deliveries")) == 3


async def test_no_url_no_webhook(client, fakes, project, services, db_sessions):
    await register(client)
    start, end = period()
    await client.post(
        "/v1/reservations",
        json={"start": start.isoformat(), "end": end.isoformat(), "cpus": 2},
        headers=service(),
    )
    async with db_sessions() as db:
        assert await started_reservations(db, start + timedelta(minutes=1)) == 0
        assert await db.scalar(text("SELECT count(*) FROM webhook_deliveries")) == 0


async def test_the_sender_does_not_follow_redirects():
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"Location": "https://elsewhere.example.org/"})

    sender = HttpSender(transport=httpx.MockTransport(handler))
    assert await sender.post("https://svc.example.org/h", b"{}", {}) == 302
    assert seen == ["https://svc.example.org/h"]
