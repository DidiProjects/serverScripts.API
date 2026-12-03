"""Closing a project (roadmap 7.2): any member or the admin; refused while a session holds it;
key and files destroyed, retried by the worker when a step fails; members told."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from app.domain.availability import align_up
from app.repositories.projects import ProjectRepository
from app.services.audit import AuditService
from app.services.notifications import Notifier
from app.services.project_close import ProjectClosing, close_projects
from tests.conftest import ADMIN_GROUP, bearer

ANA = ("ana", [])
ADMIN = {"username": "root", "groups": [ADMIN_GROUP], "mfa": True}


async def with_storage(db_sessions, storage, key_store):
    storage.created["painel"] = {"key": "k", "limit": 1}
    key_store.keys["painel"] = "k"
    async with db_sessions() as db:
        await db.execute(text("UPDATE people SET email = username || '@example.org'"))
        await db.execute(
            text(
                "INSERT INTO project_members (project_id, person_id) "
                "SELECT p.id, pe.id FROM projects p, people pe WHERE p.slug = 'painel' ON CONFLICT DO NOTHING"
            )
        )
        await db.commit()


def close(client, headers, confirm="painel", url="/v1/projects/painel"):
    return client.request("DELETE", url, json={"confirm": confirm}, headers=headers)


async def state(db_sessions):
    async with db_sessions() as db:
        return (
            await db.execute(text("SELECT state, close_reason FROM projects WHERE slug = 'painel'"))
        ).one()


async def test_a_member_closes_and_everything_goes(
    client, fakes, project, storage, key_store, mailer, db_sessions
):
    await with_storage(db_sessions, storage, key_store)

    reply = await close(client, bearer(*ANA))

    assert (reply.status_code, reply.json()) == (202, {"slug": "painel", "state": "closed"})
    assert tuple(await state(db_sessions)) == ("closed", "member")
    assert (storage.destroyed, "painel" in key_store.keys) == (["painel"], False)
    assert sorted(to for to, _, _ in mailer.sent) == ["ana@example.org", "bia@example.org"]
    assert "Ana" in mailer.sent[0][2]
    async with db_sessions() as db:
        assert await db.scalar(text("SELECT count(*) FROM events_outbox WHERE type = 'project.closed'")) == 1
    assert (await client.get("/v1/projects/painel", headers=bearer(*ANA))).status_code == 404


async def test_a_session_or_a_booking_holds_the_project(
    client, fakes, project, storage, key_store, db_sessions
):
    await with_storage(db_sessions, storage, key_store)
    start = align_up(datetime.now(UTC) + timedelta(hours=2), timedelta(minutes=30))
    booking = {
        "project": "painel",
        "ide": "rstudio",
        "cpus": 2,
        "hours": 1,
        "mode": "scheduled",
        "start": start.isoformat(),
    }
    assert (await client.post("/v1/sessions", json=booking, headers=bearer(*ANA))).status_code == 201

    refused = await close(client, bearer(*ANA))

    assert (refused.status_code, refused.json()["code"]) == (409, "project_in_use")
    assert tuple(await state(db_sessions)) == ("active", None)
    assert storage.destroyed == [] and "painel" in key_store.keys
    assert (await close(client, bearer(*ANA), confirm="outro")).status_code == 422
    assert (await close(client, bearer("caio", []))).status_code == 404


async def test_a_failed_step_is_finished_by_the_worker(
    client, fakes, project, storage, key_store, mailer, db_sessions
):
    await with_storage(db_sessions, storage, key_store)
    storage.fail_next = "io_error"

    reply = await close(client, bearer(*ANA))

    assert reply.json()["state"] == "closing"
    assert "painel" not in key_store.keys  # the key goes first: the files are unreadable already
    assert (await client.get("/v1/projects/painel", headers=bearer(*ANA))).status_code == 404
    async with db_sessions() as db:
        closing = ProjectClosing(
            ProjectRepository(db), AuditService(db), storage, key_store, Notifier(db, mailer)
        )
        assert await close_projects(closing) == 1
    assert tuple(await state(db_sessions)) == ("closed", "member")
    assert storage.destroyed == ["painel"]


async def test_the_admin_closes(client, fakes, project, storage, key_store, mailer, db_sessions):
    await with_storage(db_sessions, storage, key_store)
    assert (await close(client, bearer(*ANA), url="/v1/admin/projects/painel")).status_code == 403
    reply = await close(client, bearer(**ADMIN), url="/v1/admin/projects/painel")
    assert (reply.status_code, reply.json()["state"]) == (202, "closed")
    assert tuple(await state(db_sessions)) == ("closed", "admin")
    assert all("o administrador" in body for _, _, body in mailer.sent)
    again = await close(client, bearer(**ADMIN), url="/v1/admin/projects/painel")
    assert again.status_code == 404
