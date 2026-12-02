"""sync_members and GET /v1/projects/{slug} (roadmap 1.2)."""

from datetime import UTC, datetime

import httpx
from sqlalchemy import text

from app.integrations.authentik.client import AuthentikClient
from app.integrations.authentik.port import AuthentikGroup, AuthentikUser
from app.repositories.people import PeopleRepository
from app.repositories.projects import ProjectRepository
from app.repositories.settings import SettingsRepository
from app.services.members import IdNumbering, MemberSync
from app.worker import Task, run_once
from tests.conftest import bearer
from tests.fakes.authentik import FakeAuthentik
from tests.fakes.slurm import FakeSlurm

NUMBERING = IdNumbering(uid_start=10000, gid_start=20000)
NOW = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)

MARINA = AuthentikUser(pk=1, username="marina", name="Marina", email="marina@example.org")
BRUNO = AuthentikUser(pk=2, username="bruno", name="Bruno", email="bruno@example.org")
CAIO = AuthentikUser(pk=3, username="caio", name="Caio", attributes={"uidNumber": 15000, "gidNumber": 15000})
GONE = AuthentikUser(pk=4, username="gone", is_active=False)


async def sync(db_sessions, authentik, slurm=None):
    async with db_sessions() as db:
        result = await MemberSync(
            authentik,
            ProjectRepository(db),
            PeopleRepository(db),
            SettingsRepository(db),
            NUMBERING,
            slurm or FakeSlurm(),
        ).run(NOW)
        await db.commit()
    return result


async def rows(db_sessions, sql, **params):
    async with db_sessions() as db:
        return (await db.execute(text(sql), params)).all()


def test_ids_follow_the_ldap_provider():
    assert NUMBERING.uid(MARINA) == 10001
    assert NUMBERING.person_gid(MARINA) == 10001
    assert NUMBERING.uid(CAIO) == 15000
    assert NUMBERING.group_gid(AuthentikGroup("exec-proj-x", num_pk=7)) == 20007
    assert (
        NUMBERING.group_gid(AuthentikGroup("exec-proj-x", num_pk=7, attributes={"gidNumber": "30000"}))
        == 30000
    )


async def test_groups_become_projects_people_and_members(db_sessions):
    authentik = FakeAuthentik(
        [
            AuthentikGroup(
                "exec-proj-painel-vendas", 1, {"name": "Painel de vendas regional"}, (MARINA, BRUNO, GONE)
            ),
            AuthentikGroup("exec-proj-tese", 2, {}, (CAIO,)),
            AuthentikGroup("exec-proj-Bad_Slug", 3, {}, (MARINA,)),
            AuthentikGroup("serverscripts:admin", 4, {}, (BRUNO,)),
        ]
    )
    result = await sync(db_sessions, authentik)
    assert (result.projects_seen, result.projects_created, result.people, result.skipped_groups) == (
        2,
        2,
        3,
        1,
    )
    projects = await rows(db_sessions, "SELECT slug, name, kind, gid, expires_at FROM projects ORDER BY slug")
    assert [p[:4] for p in projects] == [
        ("painel-vendas", "Painel de vendas regional", "team", 20001),
        ("tese", "tese", "individual", 20002),
    ]
    assert projects[0][4] == datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
    people = await rows(db_sessions, "SELECT username, uid, gid FROM people ORDER BY username")
    assert people == [("bruno", 10002, 10002), ("caio", 15000, 15000), ("marina", 10001, 10001)]
    members = await rows(
        db_sessions,
        "SELECT p.slug, pe.username FROM project_members m JOIN projects p ON p.id = m.project_id "
        "JOIN people pe ON pe.id = m.person_id ORDER BY 1, 2",
    )
    assert members == [("painel-vendas", "bruno"), ("painel-vendas", "marina"), ("tese", "caio")]


async def test_a_second_run_follows_changes_and_keeps_what_is_not_its_to_change(db_sessions):
    group = AuthentikGroup("exec-proj-painel-vendas", 1, {"name": "Painel"}, (MARINA, BRUNO))
    await sync(db_sessions, FakeAuthentik([group]))
    renamed = AuthentikUser(pk=1, username="marina.s", name="Marina S.")
    changed = AuthentikGroup("exec-proj-painel-vendas", 99, {"name": "Painel novo"}, (renamed,))
    result = await sync(db_sessions, FakeAuthentik([changed]))
    assert result.projects_created == 0
    assert await rows(db_sessions, "SELECT name, gid FROM projects") == [("Painel novo", 20001)]
    assert await rows(db_sessions, "SELECT username, uid FROM people WHERE uid = 10001") == [
        ("marina.s", 10001)
    ]
    members = await rows(
        db_sessions, "SELECT pe.username FROM project_members m JOIN people pe ON pe.id = m.person_id"
    )
    assert members == [("marina.s",)]
    # The group is gone: the project stays (closing is a decision, not a sync's side effect).
    await sync(db_sessions, FakeAuthentik([]))
    assert await rows(db_sessions, "SELECT state FROM projects") == [("active",)]


async def test_each_project_gets_its_slurm_account_with_its_active_members(db_sessions):
    slurm = FakeSlurm()
    group = AuthentikGroup("exec-proj-painel-vendas", 1, {}, (MARINA, BRUNO, GONE))
    await sync(db_sessions, FakeAuthentik([group, AuthentikGroup("exec-proj-tese", 2, {}, (CAIO,))]), slurm)
    assert slurm.accounts == {"proj-painel-vendas": {"marina", "bruno"}, "proj-tese": {"caio"}}
    # Bruno leaves the group: his association goes with him.
    await sync(
        db_sessions, FakeAuthentik([AuthentikGroup("exec-proj-painel-vendas", 1, {}, (MARINA,))]), slurm
    )
    assert slurm.accounts["proj-painel-vendas"] == {"marina"}


async def test_slurm_refusing_an_account_does_not_undo_the_sync(db_sessions):
    slurm = FakeSlurm()
    slurm.refuse_accounts = True
    result = await sync(db_sessions, FakeAuthentik([AuthentikGroup("exec-proj-tese", 2, {}, (CAIO,))]), slurm)
    assert (result.projects_created, result.slurm_failures) == (1, 1)
    assert await rows(db_sessions, "SELECT slug FROM projects") == [("tese",)]


async def test_project_detail_for_members_only(client, db_sessions):
    await sync(
        db_sessions,
        FakeAuthentik([AuthentikGroup("exec-proj-painel-vendas", 1, {"name": "Painel"}, (MARINA, BRUNO))]),
    )
    response = await client.get(
        "/v1/projects/painel-vendas", headers=bearer("marina", ["exec-proj-painel-vendas"])
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["members"] == [
        {"username": "bruno", "display_name": "Bruno"},
        {"username": "marina", "display_name": "Marina"},
    ]
    assert body["disk"] == {"used": 0, "quota": 21474836480}
    assert (body["class"], body["kind"], body["lock"]) == ("normal", "team", None)
    other = await client.get("/v1/projects/painel-vendas", headers=bearer("caio", []))
    assert (other.status_code, other.json()["code"]) == (404, "not_found")


async def test_worker_runs_a_task_under_its_lock_once(db_sessions):
    calls = []

    async def run(db):
        calls.append(1)

    task = Task("test_task", 60, run)
    async with db_sessions() as holder, db_sessions() as other:
        await holder.execute(text("SELECT pg_advisory_lock(:k)"), {"k": task.lock_key})
        assert await run_once(task, other) is False
        await holder.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": task.lock_key})
        assert await run_once(task, other) is True
    assert calls == [1]


async def test_authentik_client_pages_and_maps_members():
    pages = {
        1: {
            "pagination": {"next": 2},
            "results": [
                {
                    "name": "exec-proj-a",
                    "num_pk": 5,
                    "attributes": {"name": "A"},
                    "users_obj": [
                        {"pk": 1, "username": "marina", "name": "Marina", "email": "", "is_active": True}
                    ],
                }
            ],
        },
        2: {"pagination": {"next": 0}, "results": [{"name": "exec-proj-b", "num_pk": 6, "users_obj": []}]},
    }
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(dict(request.url.params))
        assert request.headers["Authorization"] == "Bearer read-only"
        return httpx.Response(200, json=pages[int(request.url.params["page"])])

    client = AuthentikClient("https://auth.test", "read-only", transport=httpx.MockTransport(handler))
    groups = await client.groups_with_prefix("exec-proj-")
    await client.close()
    assert [g.name for g in groups] == ["exec-proj-a", "exec-proj-b"]
    assert groups[0].users[0].email is None and groups[0].attributes == {"name": "A"}
    assert seen[0]["name__startswith"] == "exec-proj-" and seen[0]["include_users"] == "true"
