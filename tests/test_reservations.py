"""External services' reservations (roadmap 8.1): a registered service books cores for its account
within its limits; a reservation leaves everyone's free periods; the admin registers services."""

import time
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from sqlalchemy import text

from app.domain.availability import align_up
from tests.conftest import ADMIN_GROUP, APPLICATIONS, KEY, bearer

ADMIN = {"username": "root", "groups": [ADMIN_GROUP], "mfa": True}
ANA = ("ana", [])


pytestmark = pytest.mark.usefixtures("services")


def service(client_id="linkedinho", application=None, audience=None) -> dict[str, str]:
    """A client-credentials token as authentik makes it: its application's issuer, aud = azp."""
    now = int(time.time())
    claims = {
        "iss": f"{APPLICATIONS}{application or client_id}/",
        "aud": audience or client_id,
        "azp": client_id,
        "sub": "a1b2",
        "scope": "openid",
        "iat": now,
        "exp": now + 3600,
    }
    return {"Authorization": f"Bearer {jwt.encode(claims, KEY, algorithm='RS256')}"}


async def register(client, **changes):
    body = {
        "authentik_client_id": "linkedinho",
        "authentik_application": "linkedinho",
        "name": "linkedinho",
        "slurm_account": "svc-linkedinho",
        **changes,
    }
    reply = await client.post("/v1/admin/clients", json=body, headers=bearer(**ADMIN))
    assert reply.status_code == 201, reply.text
    return reply.json()


def next_week(hours=2):
    """Next week's Monday at 10:00 UTC: within the booking lead whatever the day, and the rest of
    that calendar week ahead of it (the weekly quota counts from Monday; "now + hours" crossed into
    the next week on Sunday evenings)."""
    today = datetime.now(UTC).replace(hour=10, minute=0, second=0, microsecond=0)
    start = today + timedelta(days=7 - today.weekday())
    return start, start + timedelta(hours=hours)


def period(hours_ahead=2, hours=2):
    start = align_up(datetime.now(UTC) + timedelta(hours=hours_ahead), timedelta(minutes=30))
    return start, start + timedelta(hours=hours)


async def test_a_reservation_leaves_the_free_periods(client, fakes, project, db_sessions):
    _, slurm = fakes
    await register(client, max_reservation_cpus=12)
    start, end = period()
    query = {"project": "painel", "cpus": 4, "hours": 1, "from": start.isoformat(), "days": 1}
    before = (await client.get("/v1/sessions/availability", params=query, headers=bearer(*ANA))).json()
    assert datetime.fromisoformat(before["windows"][0]["start"]) <= start

    reply = await client.post(
        "/v1/reservations",
        json={"start": start.isoformat(), "end": end.isoformat(), "cpus": 10},
        headers=service(),
    )

    assert reply.status_code == 201, reply.text
    body = reply.json()
    assert (body["cpus"], body["memory_mb"], body["state"]) == (10, 10 * 2457, "active")
    [held] = slurm.reservation_list
    assert (held.start, held.end, held.cpus) == (start, end, 10)
    assert slurm.reservation_users[held.name] == "account:svc-linkedinho"
    after = (await client.get("/v1/sessions/availability", params=query, headers=bearer(*ANA))).json()
    starts = [datetime.fromisoformat(w["start"]) for w in after["windows"]]
    # 16 cores - 4 slack - 10 reserved: no 4-core session overlaps the reservation.
    assert all(s >= end or s + timedelta(hours=1) <= start for s in starts)
    assert [r["id"] for r in (await client.get("/v1/reservations", headers=service())).json()] == [body["id"]]

    assert (await client.delete(f"/v1/reservations/{body['id']}", headers=service())).status_code == 204
    assert slurm.reservation_list == []
    assert (await client.get("/v1/reservations", headers=service())).json() == []


async def test_limits_quota_and_conflicts(client, fakes, project, db_sessions):
    await register(client, max_reservation_cpus=8, weekly_hours=4)
    start, end = next_week(hours=2)

    def book(s, e, cpus):
        return client.post(
            "/v1/reservations",
            json={"start": s.isoformat(), "end": e.isoformat(), "cpus": cpus},
            headers=service(),
        )

    too_many = await book(start, end, 9)
    assert (too_many.status_code, too_many.json()["code"]) == (422, "limit_exceeded")
    off_slot = await book(start + timedelta(minutes=10), end, 2)
    assert off_slot.json()["code"] == "invalid_request"
    assert (await book(start, end, 8)).status_code == 201
    conflict = await book(start, end, 8)  # 16 - 4 slack - 8 = 4 left
    assert (conflict.status_code, conflict.json()["code"]) == (409, "reservation_conflict")
    later = start + timedelta(hours=4)
    quota = await book(later, later + timedelta(hours=3), 1)  # 2 + 3 > 4 weekly hours
    assert (quota.status_code, quota.json()["code"]) == (422, "quota_exceeded")
    async with db_sessions() as db:
        assert await db.scalar(text("SELECT count(*) FROM reservations")) == 1


async def test_only_registered_active_services(client, fakes, project):
    start, end = period()
    body = {"start": start.isoformat(), "end": end.isoformat(), "cpus": 2}

    async def status(headers):
        return (await client.post("/v1/reservations", json=body, headers=headers)).status_code

    assert await status(service("unknown")) == 401
    assert await status(bearer(*ANA)) == 401
    registered = await register(client)
    assert await status(service()) == 201
    # Signed by another application of the same authentik, or meant for another audience.
    assert await status(service(application="trem")) == 401
    assert await status(service(audience="serverscripts")) == 401
    suspended = await client.put(
        f"/v1/admin/clients/{registered['id']}", json={"state": "suspended"}, headers=bearer(**ADMIN)
    )
    assert suspended.json()["state"] == "suspended"
    assert (await client.post("/v1/reservations", json=body, headers=service())).status_code == 403


async def test_a_service_without_its_application_is_refused_until_the_admin_sets_it(
    client, fakes, project, db_sessions
):
    registered = await register(client)
    async with db_sessions() as db:
        await db.execute(text("UPDATE clients SET authentik_application = NULL"))
        await db.commit()
    start, end = period()
    body = {"start": start.isoformat(), "end": end.isoformat(), "cpus": 2}
    assert (await client.post("/v1/reservations", json=body, headers=service())).status_code == 401

    changed = await client.put(
        f"/v1/admin/clients/{registered['id']}",
        json={"authentik_application": "linkedinho"},
        headers=bearer(**ADMIN),
    )

    assert changed.json()["authentik_application"] == "linkedinho"
    assert (await client.post("/v1/reservations", json=body, headers=service())).status_code == 201


async def test_the_admin_registers_and_changes_services(client, fakes, project, db_sessions):
    created = await register(client, weekly_hours=10)
    again = await client.post(
        "/v1/admin/clients",
        json={
            "authentik_client_id": "linkedinho",
            "authentik_application": "x",
            "name": "x",
            "slurm_account": "svc-x",
        },
        headers=bearer(**ADMIN),
    )
    assert again.status_code == 409
    changed = await client.put(
        f"/v1/admin/clients/{created['id']}",
        json={"name": "LinkedInho", "client_class": "fundo", "max_reservation_cpus": 4},
        headers=bearer(**ADMIN),
    )
    assert (
        changed.json()["name"],
        changed.json()["client_class"],
        changed.json()["max_reservation_cpus"],
    ) == (
        "LinkedInho",
        "fundo",
        4,
    )
    [listed] = (await client.get("/v1/admin/clients", headers=bearer(**ADMIN))).json()
    assert listed["weekly_hours"] == 10.0
    assert (await client.get("/v1/admin/clients", headers=bearer(*ANA))).status_code == 403
    async with db_sessions() as db:
        details = await db.scalar(text("SELECT details FROM audit_events WHERE action = 'client.changed'"))
    assert details == {"client_class": "fundo", "max_reservation_cpus": 4, "relabeled": True}
