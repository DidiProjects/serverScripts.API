"""A queued session's estimate (roadmap 4.4): an event for every change, one e-mail per 30 minutes
gained, never one per small move."""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from tests.conftest import bearer

ANA = ("ana", [])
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


async def test_no_mail_without_an_address(client, fakes, project, mailer, db_sessions):
    hub, slurm = fakes
    async with db_sessions() as db:
        await db.execute(text("UPDATE people SET email = NULL"))
        await db.commit()
    session = (await client.post("/v1/sessions", json=ASK, headers=bearer(*ANA))).json()
    job_id = hub.servers[("ana", "painel")].job_id
    first = datetime.now(UTC) + timedelta(hours=3)
    for moment in (first, first - timedelta(hours=1)):
        slurm.set_state(job_id, "PENDING", start_time=moment)
        await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))
    assert mailer.sent == []


async def test_the_session_s_life_by_e_mail(client, fakes, project, mailer, prep_status, db_sessions):
    """Ready, packages that failed and the end each send one e-mail; ending it yourself sends none."""
    hub, slurm = fakes
    async with db_sessions() as db:
        await db.execute(text("UPDATE people SET email = 'ana@example.org' WHERE username = 'ana'"))
        await db.commit()
    body = {**ASK, "packages": {"r": ["dplyr"]}}
    session = (await client.post("/v1/sessions", json=body, headers=bearer(*ANA))).json()
    [prep_id] = slurm.jobs
    prep_status.files[("painel", uuid.UUID(session["id"]))] = {
        "state": "partial",
        "total": 1,
        "installed": 0,
        "failed": [{"runtime": "r", "package": "dplyr", "reason": "not found"}],
    }
    slurm.set_state(prep_id, "COMPLETED")
    await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))
    job_id = hub.servers[("ana", "painel")].job_id
    slurm.set_state(job_id, "RUNNING", start_time=datetime.now(UTC))
    await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))
    hub.mark_ready("ana", "painel")
    await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))
    slurm.set_state(job_id, "TIMEOUT")
    ended = (await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))).json()

    assert (ended["state"], ended["end_reason"]) == ("ended", "time_limit")
    subjects = [subject for _, subject, _ in mailer.sent]
    assert subjects == [
        "Alguns pacotes não foram instalados em Painel",
        "Sua sessão em Painel está pronta",
        "Sua sessão em Painel terminou",
    ]
    assert "dplyr (r)" in mailer.sent[0][2] and "o tempo pedido acabou" in mailer.sent[2][2]
    assert all(page and page.startswith("<!doctype html>") for page in mailer.html)
    async with db_sessions() as db:
        kinds = (
            await db.execute(text("SELECT type FROM events_outbox WHERE NOT audience ? 'admin' ORDER BY id"))
        ).scalars()
    assert list(kinds) == ["session.ready", "session.ended"]

    # Ending it yourself: an event, no e-mail.
    again = (await client.post("/v1/sessions", json=ASK, headers=bearer(*ANA))).json()
    second = hub.servers[("ana", "painel")].job_id
    slurm.set_state(second, "RUNNING", start_time=datetime.now(UTC))
    await client.get(f"/v1/sessions/{again['id']}", headers=bearer(*ANA))
    await client.post(f"/v1/sessions/{again['id']}/end", headers=bearer(*ANA))
    assert (await client.get(f"/v1/sessions/{again['id']}", headers=bearer(*ANA))).json()["state"] == "ended"
    assert len(mailer.sent) == 3
