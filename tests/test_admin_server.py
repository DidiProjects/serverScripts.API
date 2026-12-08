"""/v1/admin server and queue (roadmap 6.1): occupancy, pause, anyone's session, job class."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from app.integrations.slurm.port import Reservation
from tests.conftest import ADMIN_GROUP, bearer

ANA = ("ana", [])
ADMIN = {"username": "root", "groups": [ADMIN_GROUP], "mfa": True}
ASK = {"project": "painel", "ide": "jupyter", "cpus": 2, "hours": 2, "mode": "asap"}


def admin():
    return bearer(**ADMIN)


async def running_session(client, fakes) -> tuple[dict, int]:
    hub, slurm = fakes
    session = (await client.post("/v1/sessions", json=ASK, headers=bearer(*ANA))).json()
    job_id = hub.servers[("ana", "painel")].job_id
    slurm.set_state(job_id, "RUNNING", start_time=datetime.now(UTC) - timedelta(minutes=30))
    hub.mark_ready("ana", "painel")
    await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))
    await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))
    return session, job_id


async def audit(db_sessions, action):
    async with db_sessions() as db:
        return await db.scalar(
            text("SELECT actor_kind FROM audit_events WHERE action = :action"), {"action": action}
        )


async def test_only_the_admin_with_a_second_factor(client, fakes, project):
    assert (await client.get("/v1/admin/server", headers=bearer(*ANA))).status_code == 403
    no_mfa = bearer("root", [ADMIN_GROUP])
    assert (await client.get("/v1/admin/queue", headers=no_mfa)).status_code == 403


async def test_the_server_and_the_queue(client, fakes, project):
    _, slurm = fakes
    session, _ = await running_session(client, fakes)
    later = datetime.now(UTC) + timedelta(hours=1)
    slurm.reservation_list.append(Reservation("svc", later, later + timedelta(hours=1), 4))

    server = (await client.get("/v1/admin/server", headers=admin())).json()
    assert (server["paused"], server["cpus_total"], server["cpus_used"]) == (False, 16, 2)
    assert server["by_class"] == [{"job_class": "normal", "cpus": 2, "jobs": 1}]
    assert server["sessions_by_state"] == {"ready": 1}

    queue = (await client.get("/v1/admin/queue", headers=admin())).json()
    [entry] = queue["sessions"]
    assert (entry["session_id"], entry["person"], entry["project"], entry["job_class"], entry["state"]) == (
        session["id"],
        "ana",
        "painel",
        "normal",
        "ready",
    )
    assert [r["cpus"] for r in queue["reservations"]] == [4]


async def test_the_admin_is_told_live_when_a_session_moves(client, fakes, project, db_sessions):
    async def told() -> list[str]:
        async with db_sessions() as db:
            rows = await db.execute(
                text("SELECT payload->>'what' FROM events_outbox WHERE type = 'admin.queue_changed'")
            )
            return [row[0] for row in rows]

    await running_session(client, fakes)
    # Asked, running and ready: each state the admin's queue shows, and its end time.
    assert set(await told()) == {"sessions"} and len(await told()) >= 3
    async with db_sessions() as db:
        audience = await db.scalar(
            text("SELECT audience FROM events_outbox WHERE type = 'admin.queue_changed' LIMIT 1")
        )
    assert audience == {"admin": True}


async def test_pausing_drains_and_refuses_new_sessions(client, fakes, project, db_sessions):
    _, slurm = fakes
    try:
        assert (await client.post("/v1/admin/server/pause", headers=admin())).status_code == 204
        assert slurm.node_states == {
            "ide": ("DRAIN", "paused by the admin"),
            "ide-net": ("DRAIN", "paused by the admin"),
        }
        refused = await client.post("/v1/sessions", json=ASK, headers=bearer(*ANA))
        assert (refused.status_code, refused.json()["code"]) == (503, "server_paused")
        assert (await client.get("/v1/admin/server", headers=admin())).json()["paused"] is True
        assert await audit(db_sessions, "server.paused") == "admin"
    finally:
        assert (await client.post("/v1/admin/server/resume", headers=admin())).status_code == 204
    assert slurm.node_states["ide"] == ("RESUME", "")
    assert (await client.post("/v1/sessions", json=ASK, headers=bearer(*ANA))).status_code == 201


async def test_the_admin_ends_and_extends_anyone_s_session(client, fakes, project, db_sessions):
    _, slurm = fakes
    session, job_id = await running_session(client, fakes)

    extended = await client.post(
        f"/v1/admin/sessions/{session['id']}/extend", json={"hours": 11}, headers=admin()
    )
    assert extended.status_code == 200, extended.text
    assert extended.json()["hours"] == 13.0  # past the person's 12 h: the admin decides
    assert slurm.time_limits[job_id] == 13 * 60
    assert await audit(db_sessions, "session.extended") == "admin"

    ended = await client.post(f"/v1/admin/sessions/{session['id']}/end", headers=admin())
    assert (ended.status_code, ended.json()["state"], ended.json()["end_reason"]) == (200, "ending", "admin")
    assert await audit(db_sessions, "session.end_requested") == "admin"
    assert (await client.post(f"/v1/admin/sessions/{session['id']}x/end", headers=admin())).status_code == 422


async def test_the_admin_changes_a_job_s_class(client, fakes, project, db_sessions):
    _, slurm = fakes
    _, job_id = await running_session(client, fakes)
    reply = await client.post(f"/v1/admin/jobs/{job_id}/class", json={"job_class": "alta"}, headers=admin())
    assert reply.status_code == 204
    assert slurm.jobs[job_id][2].qos == "alta"
    assert await audit(db_sessions, "job.class_changed") == "admin"
    bad = await client.post(f"/v1/admin/jobs/{job_id}/class", json={"job_class": "vip"}, headers=admin())
    assert bad.status_code == 422
