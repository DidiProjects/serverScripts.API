"""What leaves the sessions (roadmap 6.5): signed batches stored whole, the 50 MB/day alert once per
session and day, and the admin's listings of egress and audit."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import text

from app.api.v1.internal.signature import get_internal_key
from tests.conftest import ADMIN_GROUP, bearer
from tests.test_keys import HMAC_KEY, signed

ANA = ("ana", ["exec-proj-painel"])
ADMIN = {"username": "root", "groups": [ADMIN_GROUP], "mfa": True}
ASK = {"project": "painel", "ide": "jupyter", "cpus": 2, "hours": 2, "mode": "asap"}
MB = 1024 * 1024


@pytest.fixture(autouse=True)
def internal_key(app):
    app.dependency_overrides[get_internal_key] = lambda: HMAC_KEY


def event(job_id, bytes_out=0, **changes):
    return {
        "at": datetime.now(UTC).isoformat(),
        "job_id": job_id,
        "source": "proxy",
        "destination": "api.example.org:443",
        "method": "CONNECT",
        "bytes_out": bytes_out,
        "bytes_in": 1000,
        "decision": "allowed",
        **changes,
    }


async def send(client, events):
    body, headers = signed({"events": events})
    return await client.post("/internal/egress/events", content=body, headers=headers)


async def session_job(client, fakes) -> tuple[dict, int]:
    hub, slurm = fakes
    session = (await client.post("/v1/sessions", json=ASK, headers=bearer(*ANA))).json()
    job_id = hub.servers[("ana", "painel")].job_id
    slurm.set_state(job_id, "RUNNING", start_time=datetime.now(UTC))
    await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))
    return session, job_id


async def test_batches_are_stored_and_tied_to_the_session(client, fakes, project, db_sessions):
    session, job_id = await session_job(client, fakes)
    reply = await send(
        client,
        [
            event(job_id),
            event(None, source="pkg", destination="pypi.org", method="GET"),
            event(
                job_id,
                source="git",
                destination="github.com/dono/repo",
                method="push",
                files=3,
                commits=1,
                decision="blocked",
                block_reason="data file",
            ),
        ],
    )
    assert (reply.status_code, reply.json()) == (202, {"stored": 3})
    listed = (await client.get("/v1/admin/egress/events", headers=bearer(**ADMIN))).json()
    assert [(e["source"], e["session_id"], e["person"]) for e in listed] == [
        ("git", session["id"], "ana"),
        ("pkg", None, None),
        ("proxy", session["id"], "ana"),
    ]
    assert (listed[0]["changes"], listed[0]["block_reason"]) == (3, "data file")
    blocked = (await client.get("/v1/admin/egress/events?decision=blocked", headers=bearer(**ADMIN))).json()
    assert len(blocked) == 1
    page = (
        await client.get(f"/v1/admin/egress/events?before={listed[1]['id']}", headers=bearer(**ADMIN))
    ).json()
    assert [e["source"] for e in page] == ["proxy"]


async def test_unsigned_paths_and_bad_batches_are_refused(client, fakes, project, db_sessions):
    unsigned = await client.post("/internal/egress/events", json={"events": [event(None)]})
    assert unsigned.status_code == 401
    assert (
        await send(client, [event(None, destination="/srv/exec/projects/painel/dados.csv")])
    ).status_code == 422
    assert (await send(client, [event(None, at="2026-12-01T10:00:00")])).status_code == 422
    assert (await send(client, [event(None)] * 501)).status_code == 422
    async with db_sessions() as db:
        assert await db.scalar(text("SELECT count(*) FROM egress_events")) == 0


async def test_over_50_mb_in_a_day_alerts_the_admin_once(client, fakes, project, db_sessions):
    session, job_id = await session_job(client, fakes)
    await send(client, [event(job_id, 30 * MB)])
    async with db_sessions() as db:
        assert (
            await db.scalar(text("SELECT count(*) FROM events_outbox WHERE type = 'admin.egress_alert'")) == 0
        )
    await send(client, [event(job_id, 25 * MB)])
    await send(client, [event(job_id, 25 * MB)])
    async with db_sessions() as db:
        alerts = (
            await db.execute(
                text("SELECT audience, payload FROM events_outbox WHERE type = 'admin.egress_alert'")
            )
        ).all()
        audited = await db.scalar(text("SELECT size_bytes FROM audit_events WHERE action = 'egress.alert'"))
    [(audience, payload)] = alerts
    assert audience == {"admin": True}
    assert (payload["session_id"], payload["project"], payload["person"], payload["bytes_out"]) == (
        session["id"],
        "painel",
        "ana",
        55 * MB,
    )
    assert audited == 55 * MB
    audit = (await client.get("/v1/admin/audit?action=egress.alert", headers=bearer(**ADMIN))).json()
    assert [(a["action"], a["actor_kind"], a["size_bytes"]) for a in audit] == [
        ("egress.alert", "platform", 55 * MB)
    ]
    project_audit = (await client.get("/v1/admin/audit?project=painel", headers=bearer(**ADMIN))).json()
    assert {a["action"] for a in project_audit} >= {"session.requested"}
    assert (await client.get("/v1/admin/audit", headers=bearer(*ANA))).status_code == 403
