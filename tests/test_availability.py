"""GET /v1/sessions/availability (roadmap 4.1), against the Slurm fake and the real database."""

from datetime import UTC, datetime, timedelta

from app.integrations.slurm.port import Reservation, SlurmError
from tests.conftest import bearer

ANA = ("ana", ["exec-proj-painel"])
BIA = ("bia", ["exec-proj-painel"])


def at(value: str) -> datetime:
    return datetime.fromisoformat(value)


async def find(client, who=ANA, **params):
    query = {"project": "painel", "cpus": 4, "hours": 2, "days": 1, **params}
    return await client.get("/v1/sessions/availability", params=query, headers=bearer(*who))


async def test_an_empty_node_is_free_now_and_bookable_after_the_lead_time(client, fakes, project):
    before = datetime.now(UTC)
    reply = await find(client)
    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert body["slot_minutes"] == 30
    assert body["asap"]["reason"] == "free"
    assert at(body["asap"]["expected_start"]) - before < timedelta(minutes=1)
    assert len(body["windows"]) == 1
    first = at(body["windows"][0]["start"])
    assert before + timedelta(minutes=30) <= first < before + timedelta(minutes=60)
    assert first.minute in (0, 30) and first.second == 0


async def test_a_reservation_moves_asap_and_the_windows(client, fakes, project):
    _, slurm = fakes
    now = datetime.now(UTC)
    slurm.reservation_list = [Reservation("svc", now - timedelta(hours=1), now + timedelta(hours=3), 12)]

    body = (await find(client)).json()

    assert body["asap"]["reason"] == "reservation"
    assert at(body["asap"]["expected_start"]) >= now + timedelta(hours=3)
    assert all(at(w["start"]) >= now + timedelta(hours=3) for w in body["windows"])
    # 16 - 12 - 2 of asap slack: 2 cores still fit now.
    small = (await find(client, cpus=2)).json()
    assert small["asap"]["reason"] == "free"


async def test_the_project_s_open_session_locks_it(client, fakes, project):
    asked = {"project": "painel", "ide": "jupyter", "cpus": 2, "hours": 2, "mode": "asap"}
    assert (await client.post("/v1/sessions", json=asked, headers=bearer(*ANA))).status_code == 201

    body = (await find(client, who=BIA)).json()

    assert body["asap"]["reason"] == "locked"
    assert at(body["windows"][0]["start"]) >= datetime.now(UTC) + timedelta(hours=2)


async def test_limits_membership_and_slurm_down(client, fakes, project, monkeypatch):
    assert (await find(client, cpus=64)).json()["code"] == "limit_exceeded"
    assert (await find(client, days=30)).json()["code"] == "limit_exceeded"
    assert (await find(client, who=("caio", ["exec-proj-outro"]))).status_code == 404

    _, slurm = fakes

    async def down():
        raise SlurmError("slurmrestd GET /reservations/ -> 500")

    monkeypatch.setattr(slurm, "reservations", down)
    reply = await find(client)
    assert (reply.status_code, reply.json()["code"]) == (503, "platform_unavailable")
