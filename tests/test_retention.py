"""Retention (roadmap 7.3), with the clock moved forward: the warning 7 days before, once; the
project closed on the date unless a session holds it; using it pushes the date."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from app.domain.availability import align_up
from app.repositories.projects import ProjectRepository
from app.repositories.settings import SettingsRepository
from app.services.audit import AuditService
from app.services.notifications import Notifier
from app.services.project_close import ProjectClosing
from app.services.retention import Retention
from tests.conftest import bearer
from tests.test_close_project import with_storage

ANA = ("ana", ["exec-proj-painel"])
NOW = datetime.now(UTC)


async def retention(db_sessions, storage, key_store, mailer, at):
    async with db_sessions() as db:
        projects = ProjectRepository(db)
        closing = ProjectClosing(projects, AuditService(db), storage, key_store, Notifier(db, mailer))
        return await Retention(projects, SettingsRepository(db), closing).run(at)


async def project_row(db_sessions):
    async with db_sessions() as db:
        return (
            await db.execute(
                text(
                    "SELECT state, close_reason, expires_at, retention_warned_at FROM projects "
                    "WHERE slug = 'painel'"
                )
            )
        ).one()


async def test_warned_once_then_closed_after_30_days(
    client, project, storage, key_store, mailer, db_sessions
):
    await with_storage(db_sessions, storage, key_store)

    assert await retention(db_sessions, storage, key_store, mailer, NOW + timedelta(days=10)) == {
        "warned": 0,
        "closed": 0,
    }
    assert await retention(db_sessions, storage, key_store, mailer, NOW + timedelta(days=24)) == {
        "warned": 1,
        "closed": 0,
    }
    assert await retention(db_sessions, storage, key_store, mailer, NOW + timedelta(days=25)) == {
        "warned": 0,
        "closed": 0,
    }
    warnings = [m for m in mailer.sent if "será encerrado" in m[1]]
    assert sorted(to for to, _, _ in warnings) == ["ana@example.org", "bia@example.org"]
    assert "Painel" in warnings[0][1] and "6 dias" in warnings[0][1]

    assert await retention(db_sessions, storage, key_store, mailer, NOW + timedelta(days=31)) == {
        "warned": 0,
        "closed": 1,
    }
    row = await project_row(db_sessions)
    assert (row.state, row.close_reason) == ("closed", "retention")
    assert storage.destroyed == ["painel"] and "painel" not in key_store.keys
    assert any(
        "falta de uso" in body
        for _, subject, body in mailer.sent
        if "encerrado" in subject and "será" not in subject
    )


async def test_a_booked_session_keeps_an_expired_project(
    client, fakes, project, storage, key_store, mailer, db_sessions
):
    await with_storage(db_sessions, storage, key_store)
    start = align_up(NOW + timedelta(hours=2), timedelta(minutes=30))
    booking = {
        "project": "painel",
        "ide": "rstudio",
        "cpus": 2,
        "hours": 1,
        "mode": "scheduled",
        "start": start.isoformat(),
    }
    assert (await client.post("/v1/sessions", json=booking, headers=bearer(*ANA))).status_code == 201
    assert await retention(db_sessions, storage, key_store, mailer, NOW + timedelta(days=31)) == {
        "warned": 0,
        "closed": 0,
    }
    assert (await project_row(db_sessions)).state == "active"


async def test_a_session_pushes_the_date_and_clears_the_warning(
    client, fakes, project, storage, key_store, mailer, db_sessions
):
    hub, slurm = fakes
    await with_storage(db_sessions, storage, key_store)
    await retention(db_sessions, storage, key_store, mailer, NOW + timedelta(days=24))
    assert (await project_row(db_sessions)).retention_warned_at is not None

    ask = {"project": "painel", "ide": "jupyter", "cpus": 2, "hours": 2, "mode": "asap"}
    session = (await client.post("/v1/sessions", json=ask, headers=bearer(*ANA))).json()
    slurm.set_state(hub.servers[("ana", "painel")].job_id, "RUNNING", start_time=datetime.now(UTC))
    await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))

    row = await project_row(db_sessions)
    assert row.retention_warned_at is None
    assert row.expires_at > datetime.now(UTC) + timedelta(days=29)
