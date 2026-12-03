"""/v1/admin/projects (roadmap 6.3): what each project holds, and quota, class, retention and
internet changed by the admin only, audited."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from tests.conftest import ADMIN_GROUP, bearer

ADMIN = {"username": "root", "groups": [ADMIN_GROUP], "mfa": True}
ANA = ("ana", ["exec-proj-painel"])
GIB = 1024**3


def admin():
    return bearer(**ADMIN)


async def ready_storage(db_sessions, storage, slug="painel"):
    storage.created[slug] = {"key": "k", "limit": 20 * GIB}
    async with db_sessions() as db:
        await db.execute(text("UPDATE projects SET storage_ready_at = now() WHERE slug = :s"), {"s": slug})
        await db.commit()


async def test_the_list_shows_space_members_and_dates(client, project, storage):
    [painel] = (await client.get("/v1/admin/projects", headers=admin())).json()
    assert (painel["slug"], painel["name"], painel["quota_bytes"], painel["project_class"]) == (
        "painel",
        "Painel",
        20 * GIB,
        "normal",
    )
    assert painel["internet_access"] is False and painel["storage_ready"] is False
    assert (await client.get("/v1/admin/projects", headers=bearer(*ANA))).status_code == 403


async def test_quota_class_retention_and_internet(client, project, storage, db_sessions):
    await ready_storage(db_sessions, storage)
    until = datetime.now(UTC) + timedelta(days=10)
    expires = datetime.now(UTC) + timedelta(days=90)
    reply = await client.put(
        "/v1/admin/projects/painel",
        json={
            "quota_bytes": 50 * GIB,
            "project_class": "alta",
            "class_until": until.isoformat(),
            "expires_at": expires.isoformat(),
            "internet_access": True,
        },
        headers=admin(),
    )
    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert (body["quota_bytes"], body["project_class"], body["internet_access"]) == (50 * GIB, "alta", True)
    assert datetime.fromisoformat(body["class_until"]) == until
    assert storage.created["painel"]["limit"] == 50 * GIB
    async with db_sessions() as db:
        details = await db.scalar(text("SELECT details FROM audit_events WHERE action = 'project.updated'"))
    assert details["internet_access"] is True and details["quota_bytes"] == 50 * GIB
    # Members see it too: the session form tells them before they ask.
    seen = await client.get("/v1/projects/painel", headers=bearer("ana", ["exec-proj-painel"]))
    assert seen.json()["internet"] is True

    back = await client.put("/v1/admin/projects/painel", json={"project_class": "normal"}, headers=admin())
    assert (back.json()["project_class"], back.json()["class_until"]) == ("normal", None)


async def test_refusals(client, project, storage, db_sessions):
    past = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    cases = [
        ({"project_class": "alta"}, 422),
        ({"project_class": "alta", "class_until": past}, 422),
        ({"class_until": (datetime.now(UTC) + timedelta(days=1)).isoformat()}, 422),
        ({"expires_at": past}, 422),
        ({"quota_bytes": 10}, 422),
        ({}, 422),
    ]
    for body, status in cases:
        assert (
            await client.put("/v1/admin/projects/painel", json=body, headers=admin())
        ).status_code == status
    assert (
        await client.put("/v1/admin/projects/nao-existe", json={"internet_access": True}, headers=admin())
    ).status_code == 404
    assert (
        await client.put("/v1/admin/projects/painel", json={"internet_access": True}, headers=bearer(*ANA))
    ).status_code == 403

    await ready_storage(db_sessions, storage)
    storage.fail_next = "io_error"
    failed = await client.put("/v1/admin/projects/painel", json={"quota_bytes": 30 * GIB}, headers=admin())
    assert failed.status_code == 503
    assert (await client.get("/v1/admin/projects", headers=admin())).json()[0]["quota_bytes"] == 20 * GIB


async def test_alta_until_a_date_gives_the_session_the_high_class(client, fakes, project, storage):
    hub, _ = fakes
    until = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    await client.put(
        "/v1/admin/projects/painel", json={"project_class": "alta", "class_until": until}, headers=admin()
    )
    ask = {"project": "painel", "ide": "jupyter", "cpus": 2, "hours": 2, "mode": "asap"}
    assert (await client.post("/v1/sessions", json=ask, headers=bearer(*ANA))).status_code == 201
    assert hub.options[("ana", "painel")]["qos"] == "alta"
