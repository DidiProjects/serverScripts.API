"""idle_check (roadmap 5.2): warn at 20 idle minutes, end at 30; a script running with the tab
closed is never ended."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from app.services.idle import IdleCheck
from app.services.sessions import build_session_service
from tests.conftest import bearer
from tests.fakes.job_activity import FakeJobActivity

ANA = ("ana", ["exec-proj-painel"])
ASK = {"project": "painel", "ide": "jupyter", "cpus": 2, "hours": 4, "mode": "asap"}
NOW = datetime.now(UTC).replace(microsecond=0)


async def ready_session(client, fakes, db_sessions) -> tuple[dict, int]:
    hub, slurm = fakes
    async with db_sessions() as db:
        await db.execute(text("UPDATE people SET email = 'ana@example.org' WHERE username = 'ana'"))
        await db.commit()
    session = (await client.post("/v1/sessions", json=ASK, headers=bearer(*ANA))).json()
    job_id = hub.servers[("ana", "painel")].job_id
    slurm.set_state(job_id, "RUNNING", start_time=NOW)
    await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))
    hub.mark_ready("ana", "painel")
    assert (await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))).json()[
        "state"
    ] == "ready"
    return session, job_id


class Clock:
    """One idle_check per minute, with the agent's sample of that minute."""

    def __init__(self, fakes, db_sessions, mailer, job_id):
        self.hub, self.slurm = fakes
        self.db_sessions, self.mailer, self.job_id = db_sessions, mailer, job_id
        self.activity = FakeJobActivity()
        self.minute, self.cpu = 0, 100.0

    async def tick(self, cpu_used: float = 0.6, browser: bool = False) -> int:
        self.minute += 1
        self.cpu += cpu_used
        at = NOW + timedelta(minutes=self.minute)
        self.activity.set(self.job_id, self.cpu, at)
        key = ("ana", "painel")
        if key in self.hub.servers:
            self.hub.servers[key] = replace(self.hub.servers[key], last_activity=at if browser else None)
        async with self.db_sessions() as db:
            service = build_session_service(db, self.hub, self.slurm, mailer=self.mailer)
            return await IdleCheck(service, self.activity).run(at)


async def events(db_sessions, kind):
    async with db_sessions() as db:
        return (
            (
                await db.execute(
                    text("SELECT payload FROM events_outbox WHERE type = :kind ORDER BY id"), {"kind": kind}
                )
            )
            .scalars()
            .all()
        )


async def test_warned_at_20_cleared_by_activity_and_ended_at_30(client, fakes, project, mailer, db_sessions):
    session, job_id = await ready_session(client, fakes, db_sessions)
    hub, slurm = fakes
    clock = Clock(fakes, db_sessions, mailer, job_id)

    for _ in range(20):  # the first tick only takes the first sample
        assert await clock.tick() == 0
    assert slurm.comments == {}
    view = (await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))).json()
    assert view.get("idle") == {"minutes": 19, "warn_at": 20, "end_at": 30}

    await clock.tick()
    [warning] = await events(db_sessions, "session.idle_warning")
    end_at = NOW + timedelta(minutes=21 + 10)
    assert datetime.fromisoformat(warning["end_at"]) == end_at
    assert slurm.comments[job_id] == f"exec-idle:{int(end_at.timestamp())}"
    [(to, subject, body)] = [m for m in mailer.sent if "parada" in m[1]]
    assert (to, "parada" in subject, "Painel" in body) == ("ana@example.org", True, True)

    # A script starts: the count and the IDE notice go away.
    await clock.tick(cpu_used=60)
    assert slurm.comments[job_id] == ""
    assert (await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))).json()["idle"] is None

    for _ in range(29):
        assert await clock.tick() == 0
    assert len(await events(db_sessions, "session.idle_warning")) == 2
    assert await clock.tick() == 1
    ended = (await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))).json()
    assert (ended["state"], ended["end_reason"]) == ("ended", "idle")
    assert ("ana", "painel") not in hub.servers
    async with db_sessions() as db:
        assert (
            await db.scalar(text("SELECT count(*) FROM audit_events WHERE action = 'session.ended_idle'"))
            == 1
        )


async def test_a_script_with_the_tab_closed_or_an_open_tab_is_never_idle(
    client, fakes, project, mailer, db_sessions
):
    session, job_id = await ready_session(client, fakes, db_sessions)
    clock = Clock(fakes, db_sessions, mailer, job_id)
    for minute in range(45):
        # A script using a quarter of a core with no browser, then an open tab with nothing running.
        ended = await (clock.tick(cpu_used=15) if minute < 25 else clock.tick(browser=True))
        assert ended == 0
    assert await events(db_sessions, "session.idle_warning") == []
    view = (await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))).json()
    assert (view["state"], view["idle"]) == ("ready", None)


async def test_without_samples_nothing_is_counted(client, fakes, project, mailer, db_sessions):
    session, _ = await ready_session(client, fakes, db_sessions)
    hub, slurm = fakes
    activity = FakeJobActivity()
    for minute in range(40):
        async with db_sessions() as db:
            service = build_session_service(db, hub, slurm, mailer=mailer)
            await IdleCheck(service, activity).run(NOW + timedelta(minutes=minute))
    view = (await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))).json()
    assert (view["state"], view["idle"]) == ("ready", None)
