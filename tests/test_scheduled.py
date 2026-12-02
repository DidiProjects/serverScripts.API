"""Scheduled sessions (roadmap 4.2): booking with a Slurm reservation, refusals, cancelling."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from app.domain.availability import align_up
from app.integrations.slurm.port import Reservation
from app.services.sessions import build_session_service, start_scheduled
from tests.conftest import bearer

ANA = ("ana", ["exec-proj-painel"])
BIA = ("bia", ["exec-proj-painel"])
SLOT = timedelta(minutes=30)


def soon(hours: float = 1) -> datetime:
    return align_up(datetime.now(UTC) + timedelta(hours=hours), SLOT)


def book(start: datetime | str, **changes):
    when = start if isinstance(start, str) else start.isoformat()
    return {
        "project": "painel",
        "ide": "rstudio",
        "cpus": 4,
        "hours": 2,
        "mode": "scheduled",
        "start": when,
        **changes,
    }


async def count(db_sessions, sql):
    async with db_sessions() as db:
        return await db.scalar(text(sql))


async def test_booking_reserves_the_cores_for_the_person_alone(client, fakes, project, db_sessions):
    _, slurm = fakes
    start = soon()
    reply = await client.post("/v1/sessions", json=book(start), headers=bearer(*ANA))
    assert reply.status_code == 201, reply.text
    body = reply.json()
    assert (body["state"], body["mode"], body["cpus"]) == ("scheduled", "scheduled", 4)
    assert (
        datetime.fromisoformat(body["queue"]["expected_start"]) == start
    )  # the booked start, for the portal

    [reservation] = slurm.reservation_list
    assert (reservation.start, reservation.end, reservation.cpus) == (start, start + timedelta(hours=2), 4)
    assert slurm.reservation_users[reservation.name] == "ana"
    stored = await count(db_sessions, "SELECT slurm_reservation FROM sessions")
    assert stored == reservation.name
    assert (
        await count(db_sessions, "SELECT count(*) FROM audit_events WHERE action = 'session.scheduled'") == 1
    )


async def test_the_project_lock_and_a_full_period_refuse(client, fakes, project, db_sessions):
    _, slurm = fakes
    start = soon()
    assert (await client.post("/v1/sessions", json=book(start), headers=bearer(*ANA))).status_code == 201

    overlapping = await client.post(
        "/v1/sessions", json=book(start + timedelta(hours=1)), headers=bearer(*BIA)
    )
    assert (overlapping.status_code, overlapping.json()["code"]) == (409, "project_locked")
    assert overlapping.json()["locked_by"] == "Ana"

    later = start + timedelta(hours=4)
    slurm.reservation_list.append(Reservation("svc", later, later + timedelta(hours=3), 10))
    full = await client.post("/v1/sessions", json=book(later), headers=bearer(*BIA))
    assert (full.status_code, full.json()["code"]) == (409, "slot_taken")
    assert await count(db_sessions, "SELECT count(*) FROM sessions") == 1
    assert len(slurm.reservation_list) == 2


async def test_when_slurm_refuses_nothing_stays(client, fakes, project, db_sessions):
    _, slurm = fakes
    slurm.refuse_reservations = True
    reply = await client.post("/v1/sessions", json=book(soon()), headers=bearer(*ANA))
    assert (reply.status_code, reply.json()["code"]) == (409, "slot_taken")
    assert await count(db_sessions, "SELECT count(*) FROM sessions") == 0
    assert slurm.reservation_list == []


async def test_the_start_must_be_a_slot_within_the_lead_times(client, fakes, project):
    off_slot = soon() + timedelta(minutes=10)
    too_soon = align_up(datetime.now(UTC), SLOT)
    too_far = soon(24 * 15)
    for start in (off_slot, too_soon, too_far):
        reply = await client.post("/v1/sessions", json=book(start), headers=bearer(*ANA))
        assert (reply.status_code, reply.json()["code"]) == (422, "invalid_request"), start
    naive = await client.post("/v1/sessions", json=book("2026-12-20T10:00:00"), headers=bearer(*ANA))
    assert naive.json()["code"] == "invalid_request"
    missing = await client.post("/v1/sessions", json={**book(soon()), "start": None}, headers=bearer(*ANA))
    assert missing.json()["code"] == "invalid_request"


async def test_cancelling_frees_the_reservation(client, fakes, project):
    _, slurm = fakes
    session = (await client.post("/v1/sessions", json=book(soon()), headers=bearer(*ANA))).json()

    cancelled = await client.post(f"/v1/sessions/{session['id']}/end", headers=bearer(*ANA))

    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["state"] == "cancelled"
    assert slurm.reservation_list == []
    again = await client.post("/v1/sessions", json=book(soon()), headers=bearer(*BIA))
    assert again.status_code == 201


async def start_due(db_sessions, fakes, prep_status, now):
    hub, slurm = fakes
    async with db_sessions() as db:
        return await start_scheduled(build_session_service(db, hub, slurm, prep_status), now)


async def weekly(db_sessions, hours: int) -> None:
    async with db_sessions() as db:
        await db.execute(
            text(
                "UPDATE admin_settings SET value = CAST(:v AS jsonb) "
                "WHERE key = 'schedule.weekly_hours_per_person'"
            ),
            {"v": str(hours)},
        )
        await db.commit()


async def test_the_weekly_hours_are_the_admin_s(client, fakes, project, db_sessions):
    # admin_settings outlives each test (conftest): put the limit back whatever happens.
    await weekly(db_sessions, 3)
    try:
        start = soon()
        if start.weekday() == 6 and start.hour >= 20:  # keep both bookings in one week
            start += timedelta(hours=6)
        assert (await client.post("/v1/sessions", json=book(start), headers=bearer(*ANA))).status_code == 201
        second = await client.post(
            "/v1/sessions", json=book(start + timedelta(hours=2)), headers=bearer(*ANA)
        )
        assert (second.status_code, second.json()["code"]) == (422, "weekly_hours_exceeded")
        assert second.json()["limit"] == 3
    finally:
        await weekly(db_sessions, 40)


async def test_thirty_minutes_before_the_ide_waits_in_its_reservation(
    client, fakes, project, prep_status, db_sessions
):
    hub, _ = fakes
    start = soon()
    session = (await client.post("/v1/sessions", json=book(start), headers=bearer(*ANA))).json()

    assert await start_due(db_sessions, fakes, prep_status, start - timedelta(minutes=40)) == 0
    assert await start_due(db_sessions, fakes, prep_status, start - timedelta(minutes=30)) == 1

    queued = (await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))).json()
    assert queued["state"] == "queued"
    assert hub.options[("ana", "painel")]["reservation"].startswith("sess-")


async def test_with_packages_the_preparation_runs_first(client, fakes, project, prep_status, db_sessions):
    hub, slurm = fakes
    start = soon()
    asked = book(start, packages={"python": ["numpy"]})
    session = (await client.post("/v1/sessions", json=asked, headers=bearer(*ANA))).json()

    assert await start_due(db_sessions, fakes, prep_status, start - timedelta(minutes=25)) == 1

    preparing = (await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))).json()
    assert preparing["state"] == "preparing"
    assert [spec.partition for spec, _, _ in slurm.jobs.values()] == ["prep"]
    assert ("ana", "painel") not in hub.options
