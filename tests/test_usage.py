"""usage_report (roadmap 5.3): an ended session's real usage, retried until accounting has it, and
"oversized" in the history."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from app.integrations.slurm.port import JobUsage
from app.services.sessions import build_session_service, usage_report
from tests.conftest import bearer

ANA = ("ana", ["exec-proj-painel"])
ASK = {"project": "painel", "ide": "rstudio", "cpus": 8, "hours": 2, "mode": "asap"}


async def ended_session(client, fakes) -> tuple[dict, int]:
    hub, slurm = fakes
    session = (await client.post("/v1/sessions", json=ASK, headers=bearer(*ANA))).json()
    job_id = hub.servers[("ana", "painel")].job_id
    slurm.set_state(job_id, "RUNNING", start_time=datetime.now(UTC))
    await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))
    slurm.set_state(job_id, "COMPLETED")
    assert (await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))).json()[
        "state"
    ] == "ended"
    return session, job_id


async def report(fakes, db_sessions, now=None):
    hub, slurm = fakes
    async with db_sessions() as db:
        return await usage_report(build_session_service(db, hub, slurm), now)


async def test_the_history_shows_what_was_used_and_if_it_was_too_much(client, fakes, project, db_sessions):
    _, slurm = fakes
    session, job_id = await ended_session(client, fakes)

    assert await report(fakes, db_sessions) == 0  # not in accounting yet: tried again next round
    slurm.usage[job_id] = JobUsage(max_memory_mb=2150, avg_cpus=1.6)
    assert await report(fakes, db_sessions) == 1
    assert await report(fakes, db_sessions) == 0

    [past] = (await client.get("/v1/sessions?state=past", headers=bearer(*ANA))).json()["items"]
    assert (past["id"], past["usage"], past["oversized"]) == (
        session["id"],
        {"max_memory_mb": 2150, "avg_cpus": 1.6},
        True,
    )


async def test_after_a_day_the_usage_is_no_longer_looked_for(client, fakes, project, db_sessions):
    _, slurm = fakes
    _, job_id = await ended_session(client, fakes)
    slurm.usage[job_id] = JobUsage(max_memory_mb=30000, avg_cpus=7.5)
    assert await report(fakes, db_sessions, datetime.now(UTC) + timedelta(hours=25)) == 0
    async with db_sessions() as db:
        assert await db.scalar(text("SELECT usage_max_mem_mb FROM sessions")) is None
    assert await report(fakes, db_sessions) == 1
    [past] = (await client.get("/v1/sessions?state=past", headers=bearer(*ANA))).json()["items"]
    assert past["oversized"] is False


async def test_the_cgroup_counts_cores_accounting_missed(client, fakes, project, db_sessions):
    # In production accounting gave 0 cores for a session held at 2 cores (2026-12-03); the job
    # cgroup, which the activity agent samples, counts every process.
    from app.domain.idle import Sample

    hub, slurm = fakes
    session, job_id = await ended_session(client, fakes)
    async with db_sessions() as db:
        started = await db.scalar(
            text("SELECT started_at FROM sessions WHERE id = :id"), {"id": session["id"]}
        )

    class Activity:
        def read(self, job: int):
            return Sample(300.0, started + timedelta(seconds=600)) if job == job_id else None

    slurm.usage[job_id] = JobUsage(max_memory_mb=2150, avg_cpus=0.0)
    async with db_sessions() as db:
        assert await usage_report(build_session_service(db, hub, slurm), None, Activity()) == 1
    [past] = (await client.get("/v1/sessions?state=past", headers=bearer(*ANA))).json()["items"]
    assert past["usage"] == {"max_memory_mb": 2150, "avg_cpus": 0.5}
