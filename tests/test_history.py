"""The IDE catalog, the person's history filters and the admin's history of people and services
(INFRA docs/plano/UX-SERVIDOR.md, 3.3 and 3.4)."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from tests.conftest import ADMIN_GROUP, bearer
from tests.test_reservations import period, register, service

ADMIN = {"username": "root", "groups": [ADMIN_GROUP], "mfa": True}
ANA = ("ana", ["exec-proj-painel"])
ASK = {"project": "painel", "ide": "rstudio", "cpus": 2, "hours": 2, "mode": "asap"}

pytestmark = pytest.mark.usefixtures("services")


async def ended_session(client, db_sessions) -> str:
    created = await client.post("/v1/sessions", json=ASK, headers=bearer(*ANA))
    assert created.status_code == 201, created.text
    started = datetime.now(UTC) - timedelta(hours=1)
    async with db_sessions() as db:
        await db.execute(
            text(
                "UPDATE sessions SET state = 'ended', end_reason = 'user', started_at = :s, ended_at = :e "
                "WHERE id = :id"
            ),
            {"s": started, "e": started + timedelta(minutes=45), "id": created.json()["id"]},
        )
        await db.commit()
    return created.json()["id"]


async def test_the_ide_catalog_says_which_can_start(client):
    ides = (await client.get("/v1/ides", headers=bearer(*ANA))).json()
    assert [(i["id"], i["available"]) for i in ides] == [
        ("jupyter", True),
        ("rstudio", True),
        ("vscode", True),
        ("terminal", False),
    ]


async def test_the_person_s_history_narrows_by_project_and_period(client, fakes, project, db_sessions):
    session_id = await ended_session(client, db_sessions)

    async def past(**params):
        reply = await client.get("/v1/sessions", params={"state": "past", **params}, headers=bearer(*ANA))
        assert reply.status_code == 200, reply.text
        return [s["id"] for s in reply.json()["items"]]

    assert await past() == [session_id]
    assert await past(project="painel") == [session_id]
    assert await past(project="outro") == []
    tomorrow = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    assert await past(**{"from": tomorrow}) == []
    assert await past(to=tomorrow) == [session_id]
    naive = await client.get(
        "/v1/sessions", params={"state": "past", "from": "2026-12-01T00:00:00"}, headers=bearer(*ANA)
    )
    assert naive.status_code == 422


async def test_the_admin_sees_people_and_services_together(client, fakes, project, files, db_sessions):
    await ended_session(client, db_sessions)
    await register(client, max_reservation_cpus=12)
    batch = await client.post(
        "/v1/llm/batches", json={"items": [{"id": "v1", "prompt": "Resuma"}]}, headers=service()
    )
    assert batch.status_code == 201, batch.text
    start, end = period()
    booked = await client.post(
        "/v1/reservations",
        json={"start": start.isoformat(), "end": end.isoformat(), "cpus": 4},
        headers=service(),
    )
    assert booked.status_code == 201, booked.text

    async def history(**params):
        reply = await client.get("/v1/admin/history", params=params, headers=bearer(**ADMIN))
        assert reply.status_code == 200, reply.text
        return reply.json()

    every = await history()
    assert sorted((e["kind"], e["what"], e["who"]) for e in every) == [
        ("person", "session", "ana"),
        ("service", "llm_batch", "linkedinho"),
        ("service", "reservation", "linkedinho"),
    ]
    session = next(e for e in every if e["what"] == "session")
    assert (
        session["ide"],
        session["project"],
        session["cpus"],
        session["duration"],
        session["end_reason"],
    ) == (
        "rstudio",
        "Painel",
        2,
        "PT45M",
        "user",
    )
    assert next(e for e in every if e["what"] == "llm_batch")["id"] == batch.json()["id"]
    reservation = next(e for e in every if e["what"] == "reservation")
    assert (reservation["cpus"], reservation["duration"]) == (4, "PT2H")
    assert [e["what"] for e in await history(kind="person")] == ["session"]
    assert sorted(e["what"] for e in await history(kind="service")) == ["llm_batch", "reservation"]
    later = (datetime.now(UTC) + timedelta(days=2)).isoformat()
    assert await history(**{"from": later}) == []


async def test_the_history_is_the_admin_s(client):
    assert (await client.get("/v1/admin/history", headers=bearer(*ANA))).status_code == 403
