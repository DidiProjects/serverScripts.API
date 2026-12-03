"""The mirror of projects outside the database (reconcile_projects), the ids the LDAP provider
gives, the authentik client and GET /v1/projects/{slug}."""

import httpx
from sqlalchemy import text

from app.core.principal import Person
from app.integrations.authentik.client import AuthentikClient
from app.integrations.authentik.port import AuthentikError, AuthentikGroup, AuthentikUser
from app.repositories.projects import ProjectRepository
from app.services.members import IdNumbering, ProjectReconcile
from app.worker import Task, run_once
from tests.conftest import add_member, bearer, project_service
from tests.fakes.authentik import FakeAuthentik
from tests.fakes.slurm import FakeSlurm

NUMBERING = IdNumbering(uid_start=10000, gid_start=20000)
MARINA = AuthentikUser(pk=1, username="marina", name="Marina", email="marina@example.org")
BRUNO = AuthentikUser(pk=2, username="bruno", name="Bruno", email="bruno@example.org")
CAIO = AuthentikUser(pk=3, username="caio", name="Caio", attributes={"uidNumber": 15000, "gidNumber": 15000})


def person(user: AuthentikUser) -> Person:
    return Person(user.username, user.name, user.email, is_user=True)


async def create(db_sessions, authentik, user=MARINA, name="Painel de vendas", slurm=None):
    async with db_sessions() as db:
        return (await project_service(db, authentik, slurm).create(person(user), name)).slug


async def reconcile(db_sessions, authentik, slurm):
    async with db_sessions() as db:
        return await ProjectReconcile(authentik, ProjectRepository(db), slurm).run()


def test_ids_follow_the_ldap_provider():
    assert NUMBERING.uid(MARINA) == 10001
    assert NUMBERING.person_gid(MARINA) == 10001
    assert NUMBERING.uid(CAIO) == 15000
    assert NUMBERING.group_gid(AuthentikGroup("exec-proj-x", num_pk=7)) == 20007
    assert (
        NUMBERING.group_gid(AuthentikGroup("exec-proj-x", num_pk=7, attributes={"gidNumber": "30000"}))
        == 30000
    )


async def test_reconcile_puts_the_mirror_group_and_the_slurm_account_back(db_sessions):
    authentik, slurm = FakeAuthentik([MARINA, BRUNO]), FakeSlurm()
    slug = await create(db_sessions, authentik, slurm=slurm)
    group = authentik.named(f"exec-proj-{slug}")
    # Someone changed the group by hand in authentik, and Slurm lost the association.
    authentik.members[group.pk] = {BRUNO.pk}
    slurm.accounts[f"proj-{slug}"] = set()

    result = await reconcile(db_sessions, authentik, slurm)

    assert (result.projects, result.added, result.removed, result.failures) == (1, 1, 1, 0)
    assert authentik.members[group.pk] == {MARINA.pk}
    assert slurm.accounts[f"proj-{slug}"] == {"marina"}


async def test_a_refusal_is_logged_and_the_next_run_tries_again(db_sessions):
    authentik, slurm = FakeAuthentik([MARINA]), FakeSlurm()
    await create(db_sessions, authentik, slurm=slurm)
    authentik.fail = True
    assert (await reconcile(db_sessions, authentik, slurm)).failures == 1
    assert (await reconcile(db_sessions, authentik, slurm)).failures == 0


async def test_project_detail_for_members_only(client, db_sessions, authentik):
    authentik.users.update({"marina": MARINA, "bruno": BRUNO})
    slug = await create(db_sessions, authentik)
    async with db_sessions() as db:
        await db.execute(
            text(
                "INSERT INTO people (username, display_name, uid, gid) "
                "VALUES ('bruno', 'Bruno', 10002, 10002)"
            )
        )
        await db.commit()
    await add_member(db_sessions, slug, "bruno")
    response = await client.get(f"/v1/projects/{slug}", headers=bearer("marina"))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["members"] == [
        {"username": "bruno", "display_name": "Bruno"},
        {"username": "marina", "display_name": "Marina"},
    ]
    assert body["disk"] == {"used": 0, "quota": 21474836480}
    assert (body["class"], body["lock"]) == ("normal", None)
    other = await client.get(f"/v1/projects/{slug}", headers=bearer("caio"))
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


async def test_authentik_client_writes_only_mirror_groups():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, request.content.decode() or None))
        assert request.headers["Authorization"] == "Bearer t"
        if request.url.path == "/api/v3/core/users/":
            return httpx.Response(
                200, json={"results": [{"pk": 1, "username": "marina", "name": "Marina", "email": ""}]}
            )
        if request.method == "POST" and request.url.path == "/api/v3/core/groups/":
            return httpx.Response(201, json={"pk": "uuid-1", "num_pk": 9, "name": "exec-proj-a"})
        if request.url.path == "/api/v3/core/groups/uuid-1/" and request.method == "GET":
            return httpx.Response(200, json={"users": [1, 2]})
        if request.url.path == "/api/v3/core/groups/gone/":
            return httpx.Response(404)
        if request.url.path.endswith("/add_user/") and b'"pk":5' in request.content.replace(b" ", b""):
            return httpx.Response(400)
        return httpx.Response(204)

    client = AuthentikClient("https://auth.test", "t", transport=httpx.MockTransport(handler))
    user = await client.user("marina")
    assert (user.pk, user.email) == (1, None)
    group = await client.create_group("exec-proj-a", {"name": "A"})
    assert (group.pk, group.num_pk) == ("uuid-1", 9)
    await client.add_user("uuid-1", 1)
    await client.remove_user("uuid-1", 1)
    assert await client.group_users("uuid-1") == {1, 2}
    assert await client.group_users("gone") is None
    await client.delete_group("gone")
    try:
        await client.add_user("uuid-1", 5)
        raise AssertionError("a refused change must raise")
    except AuthentikError:
        pass
    await client.close()
    assert seen[1] == ("POST", "/api/v3/core/groups/", '{"name":"exec-proj-a","attributes":{"name":"A"}}')
