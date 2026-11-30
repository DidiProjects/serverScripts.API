"""A queued session's estimate (roadmap 4.4): an event for every change, one e-mail per 30 minutes
gained, never one per small move."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from tests.conftest import bearer

ANA = ("ana", ["exec-proj-painel"])
ASK = {"project": "painel", "ide": "jupyter", "cpus": 2, "hours": 2, "mode": "asap"}


async def test_one_mail_per_half_hour_gained(client, fakes, project, mailer, db_sessions):
    hub, slurm = fakes
    async with db_sessions() as db:
        await db.execute(text("UPDATE people SET email = 'ana@example.org' WHERE username = 'ana'"))
        await db.commit()
    session = (await client.post("/v1/sessions", json=ASK, headers=bearer(*ANA))).json()
    job_id = hub.servers[("ana", "painel")].job_id
    first = datetime.now(UTC).replace(microsecond=0) + timedelta(hours=3)

    async def estimate(moment):
        slurm.set_state(job_id, "PENDING", start_time=moment)
        return (await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))).json()

    assert (await estimate(first))["queue"]["expected_start"] is not None
    await estimate(first - timedelta(minutes=10))
    assert mailer.sent == []
    await estimate(first - timedelta(minutes=35))
    assert len(mailer.sent) == 1
    to, subject, body = mailer.sent[0]
    assert (to, "mais cedo" in subject, "Painel" in body) == ("ana@example.org", True, True)
    await estimate(first - timedelta(minutes=50))
    assert len(mailer.sent) == 1
    await estimate(first - timedelta(minutes=70))
    assert len(mailer.sent) == 2
    # Later again: an event, no e-mail.
    await estimate(first)
    assert len(mailer.sent) == 2

    async with db_sessions() as db:
        events = (
            (
                await db.execute(
                    text(
                        "SELECT payload->>'earlier' FROM events_outbox "
                        "WHERE type = 'session.estimate_changed' ORDER BY id"
                    )
                )
            )
            .scalars()
            .all()
        )
    assert events == ["true", "true", "true", "true", "false"]


async def test_no_mail_without_an_address(client, fakes, project, mailer):
    hub, slurm = fakes
    session = (await client.post("/v1/sessions", json=ASK, headers=bearer(*ANA))).json()
    job_id = hub.servers[("ana", "painel")].job_id
    first = datetime.now(UTC) + timedelta(hours=3)
    for moment in (first, first - timedelta(hours=1)):
        slurm.set_state(job_id, "PENDING", start_time=moment)
        await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))
    assert mailer.sent == []
