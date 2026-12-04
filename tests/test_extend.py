"""Session life (roadmap 5.1): more time, other cores while waiting, warnings before the end."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from app.domain.availability import align_up
from app.integrations.slurm.port import Reservation
from app.services import node
from app.services.sessions import build_session_service, end_warnings
from tests.conftest import bearer

ANA = ("ana", [])
BIA = ("bia", [])
ASK = {"project": "painel", "ide": "jupyter", "cpus": 2, "hours": 2, "mode": "asap"}


async def open_session(client, fakes, started: datetime) -> tuple[dict, int]:
    """Ana's 2-hour session, running since `started` and ready."""
    hub, slurm = fakes
    session = (await client.post("/v1/sessions", json=ASK, headers=bearer(*ANA))).json()
    job_id = hub.servers[("ana", "painel")].job_id
    slurm.set_state(job_id, "RUNNING", start_time=started, end_time=started + timedelta(hours=2))
    await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))
    hub.mark_ready("ana", "painel")
    ready = (await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))).json()
    assert ready["state"] == "ready"
    return ready, job_id


def extend(client, session, hours=1, who=ANA):
    return client.post(f"/v1/sessions/{session['id']}/extend", json={"hours": hours}, headers=bearer(*who))


async def scalar(db_sessions, sql):
    async with db_sessions() as db:
        return await db.scalar(text(sql))


async def test_extending_moves_the_end_in_slurm_and_in_the_lock(client, fakes, project, db_sessions):
    _, slurm = fakes
    started = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=1)
    session, job_id = await open_session(client, fakes, started)

    reply = await extend(client, session)

    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert (body["hours"], datetime.fromisoformat(body["ends_at"])) == (3.0, started + timedelta(hours=3))
    assert slurm.time_limits[job_id] == 180
    assert await scalar(db_sessions, "SELECT upper(period) FROM sessions") == started + timedelta(hours=3)
    assert (
        await scalar(db_sessions, "SELECT count(*) FROM audit_events WHERE action = 'session.extended'") == 1
    )


async def test_a_reservation_after_the_end_refuses_more_time(client, fakes, project, db_sessions):
    _, slurm = fakes
    started = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=1)
    session, job_id = await open_session(client, fakes, started)
    end = started + timedelta(hours=2)
    slurm.reservation_list.append(
        Reservation("svc", end + timedelta(minutes=30), end + timedelta(hours=3), 15)
    )

    reply = await extend(client, session)

    assert (reply.status_code, reply.json()["code"], reply.json()["reason"]) == (
        409,
        "cannot_extend",
        "taken",
    )
    assert job_id not in slurm.time_limits
    assert await scalar(db_sessions, "SELECT hours FROM sessions") == 2
    # Room for the session's cores beside the reservation: allowed.
    slurm.reservation_list[0] = Reservation("svc", end, end + timedelta(hours=3), 14)
    assert (await extend(client, session)).status_code == 200


async def test_the_next_booking_of_the_project_refuses_more_time(client, fakes, project, db_sessions):
    _, slurm = fakes
    # Started as asked, so its lock ends with it; the booking right after that end.
    started = datetime.now(UTC)
    session, job_id = await open_session(client, fakes, started)
    booked = align_up(started + timedelta(hours=2), timedelta(minutes=30))
    booking = {**ASK, "mode": "scheduled", "start": booked.isoformat()}
    assert (await client.post("/v1/sessions", json=booking, headers=bearer(*BIA))).status_code == 201

    reply = await extend(client, session)

    assert (reply.status_code, reply.json()["code"]) == (409, "cannot_extend")
    assert job_id not in slurm.time_limits


async def test_who_when_and_how_much(client, fakes, project):
    waiting = (await client.post("/v1/sessions", json=ASK, headers=bearer(*ANA))).json()
    refused = await extend(client, waiting)
    assert (refused.status_code, refused.json()["code"], refused.json()["reason"]) == (
        409,
        "cannot_extend",
        "not_open",
    )
    await client.post(f"/v1/sessions/{waiting['id']}/end", headers=bearer(*ANA))

    session, _ = await open_session(client, fakes, datetime.now(UTC) - timedelta(hours=1))
    assert (await extend(client, session, who=BIA)).status_code == 403
    too_long = await extend(client, session, hours=11)
    assert (too_long.status_code, too_long.json()["code"]) == (422, "limit_exceeded")
    half = await extend(client, session, hours=0.5)
    assert (half.status_code, half.json()["code"]) == (422, "invalid_request")


async def test_a_waiting_session_changes_its_cores_in_its_place(client, fakes, project, db_sessions):
    hub, slurm = fakes
    session = (await client.post("/v1/sessions", json=ASK, headers=bearer(*ANA))).json()
    job_id = hub.servers[("ana", "painel")].job_id

    def resize(cpus, who=ANA):
        return client.post(f"/v1/sessions/{session['id']}/resize", json={"cpus": cpus}, headers=bearer(*who))

    assert (await resize(1, who=BIA)).status_code == 403
    assert (await resize(64)).json()["code"] == "limit_exceeded"
    reply = await resize(1)
    assert reply.status_code == 200, reply.text
    assert (reply.json()["cpus"], reply.json()["memory_mb"], reply.json()["state"]) == (1, 2457, "queued")
    assert slurm.jobs[job_id][2].cpus == 1
    # The job's memory goes with its cores: job 27 kept 16 cores' worth and never fit (2026-12-04).
    assert slurm.job_memory_per_cpu[job_id] == 2457
    assert (
        await scalar(db_sessions, "SELECT count(*) FROM audit_events WHERE action = 'session.resized'") == 1
    )
    slurm.node_cpus["ide"] = 3
    node.forget()
    beyond = await resize(4)
    assert (beyond.json()["code"], beyond.json()["cpus"]) == ("limit_exceeded", [1, 3])

    slurm.set_state(job_id, "RUNNING", start_time=datetime.now(UTC))
    running = await resize(2)
    assert (running.status_code, running.json()["code"]) == (422, "invalid_request")
    assert slurm.jobs[job_id][2].cpus == 1


async def test_warnings_at_30_and_5_minutes_once_each(client, fakes, project, mailer, db_sessions):
    hub, slurm = fakes
    async with db_sessions() as db:
        await db.execute(text("UPDATE people SET email = 'ana@example.org' WHERE username = 'ana'"))
        await db.commit()
    now = datetime.now(UTC).replace(microsecond=0)
    session, _ = await open_session(client, fakes, now - timedelta(minutes=95))

    async def warn(at):
        async with db_sessions() as db:
            return await end_warnings(build_session_service(db, hub, slurm, mailer=mailer), at)

    assert await warn(now - timedelta(minutes=10)) == 0
    assert await warn(now) == 1
    assert await warn(now + timedelta(minutes=1)) == 0
    assert await warn(now + timedelta(minutes=21)) == 1
    assert await warn(now + timedelta(minutes=22)) == 0
    assert await warn(now + timedelta(minutes=26)) == 0

    [(to, subject, body)] = [m for m in mailer.sent if "termina" in m[1]]
    assert (to, "30 minutos" in subject, "Painel" in body) == ("ana@example.org", True, True)
    async with db_sessions() as db:
        rows = (
            await db.execute(
                text(
                    "SELECT audience->>'person', payload->>'minutes_left' FROM events_outbox "
                    "WHERE type = 'session.ending' ORDER BY id"
                )
            )
        ).all()
    assert [tuple(r) for r in rows] == [("ana", "30"), ("ana", "5")]

    # More time: the new end is warned again.
    assert (await extend(client, session)).status_code == 200
    assert await warn(now + timedelta(minutes=21)) == 0
    assert await warn(now + timedelta(minutes=60)) == 1
    assert len([m for m in mailer.sent if "termina" in m[1]]) == 2
