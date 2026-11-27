"""Reconciliation and the job events (roadmap 3.4): the state converges with or without the hooks."""

import hashlib
import hmac
import json

import pytest

from app.api.v1.internal.signature import get_internal_key
from app.services.sessions import build_session_service, reconcile
from tests.conftest import bearer
from tests.test_sessions import ANA, ask

KEY = bytes(range(32))


@pytest.fixture(autouse=True)
def internal_key(app):
    app.dependency_overrides[get_internal_key] = lambda: KEY


def signed(payload: dict, key: bytes = KEY) -> tuple[bytes, dict[str, str]]:
    body = json.dumps(payload).encode()
    return body, {
        "Content-Type": "application/json",
        "X-Internal-Signature": "sha256=" + hmac.new(key, body, hashlib.sha256).hexdigest(),
    }


async def started_session(client, fakes, db_sessions):
    """A session whose job id the API already knows (learned from the hub on a first read)."""
    hub, _ = fakes
    session = (await client.post("/v1/sessions", json=ask(), headers=bearer(*ANA))).json()
    await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))
    return session, hub.servers[("ana", "painel")].job_id


async def test_signature_is_required(client, fakes, project):
    body, headers = signed({"job_id": 1, "event": "start", "state": "RUNNING", "exit_code": None})
    assert (await client.post("/internal/slurm/events", content=body, headers=headers)).status_code == 202
    _, wrong = signed({"job_id": 1, "event": "start"}, key=b"x" * 32)
    for bad in ({"Content-Type": "application/json"}, wrong):
        response = await client.post("/internal/slurm/events", content=body, headers=bad)
        assert (response.status_code, response.json()["code"]) == (401, "unauthorized")
    # The same signature over another body is refused too.
    tampered = body.replace(b'"job_id": 1', b'"job_id": 2')
    assert (await client.post("/internal/slurm/events", content=tampered, headers=headers)).status_code == 401


async def test_a_start_event_moves_the_session_at_once(client, fakes, db_sessions, project):
    _, slurm = fakes
    _, job_id = await started_session(client, fakes, db_sessions)
    slurm.set_state(job_id, "RUNNING")
    body, headers = signed({"job_id": job_id, "event": "start", "state": "RUNNING", "exit_code": None})
    reply = await client.post("/internal/slurm/events", content=body, headers=headers)
    assert reply.json() == {"known": True}
    async with db_sessions() as db:
        from sqlalchemy import text

        state = await db.scalar(text("SELECT state FROM sessions WHERE slurm_job_id = :j"), {"j": job_id})
    assert state == "starting"


async def test_without_hooks_the_reconciliation_converges(client, fakes, db_sessions, project):
    hub, slurm = fakes
    session, job_id = await started_session(client, fakes, db_sessions)
    slurm.set_state(job_id, "RUNNING")
    hub.mark_ready("ana", "painel")
    async with db_sessions() as db:
        assert await reconcile(build_session_service(db, hub, slurm)) == 1
        await db.commit()
    view = (await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))).json()
    assert view["state"] == "ready"

    slurm.set_state(job_id, "TIMEOUT")
    async with db_sessions() as db:
        await reconcile(build_session_service(db, hub, slurm))
        await db.commit()
    ended = (await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))).json()
    assert (ended["state"], ended["end_reason"]) == ("ended", "time_limit")


async def test_one_broken_session_does_not_stop_the_others(client, fakes, db_sessions, project):
    hub, slurm = fakes
    await started_session(client, fakes, db_sessions)

    async def broken(*args):
        raise RuntimeError("hub down")

    hub.server = broken
    async with db_sessions() as db:
        assert await reconcile(build_session_service(db, hub, slurm)) == 0
