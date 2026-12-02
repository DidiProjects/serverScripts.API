"""Linked repositories (roadmap 7.4): any member links a GitHub repository the platform's app can
reach; unlinking removes it from the git-gateway; sync_repos reapplies what the gateway lacks."""

import httpx
import pytest
from sqlalchemy import text

from app.api.v1.integrations import get_git_gateway
from app.integrations.git_gateway.client import GitGatewayClient
from app.integrations.git_gateway.port import GitGatewayError
from app.repositories.repos import RepoRepository
from app.services.repos import repo_of, sync_repos
from tests.conftest import bearer
from tests.fakes.git_gateway import FakeGitGateway

ANA = ("ana", ["exec-proj-painel"])
URL = "/v1/projects/painel/repos"


@pytest.fixture
def git(app) -> FakeGitGateway:
    gateway = FakeGitGateway()
    app.dependency_overrides[get_git_gateway] = lambda: gateway
    return gateway


async def test_a_member_links_and_unlinks(client, project, git, db_sessions):
    reply = await client.post(
        URL, json={"url": "https://github.com/dono/painel.git", "mode": "read"}, headers=bearer(*ANA)
    )
    assert reply.status_code == 201, reply.text
    repo = reply.json()
    assert (repo["url"], repo["mode"], repo["linked_by"]) == ("https://github.com/dono/painel", "read", "ana")
    assert git.linked == {"painel": {"dono/painel": "read"}}
    assert [r["id"] for r in (await client.get(URL, headers=bearer(*ANA))).json()] == [repo["id"]]

    again = await client.post(URL, json={"url": "https://github.com/dono/painel"}, headers=bearer(*ANA))
    assert (again.status_code, again.json()["code"]) == (409, "already_exists")

    assert (await client.delete(f"{URL}/{repo['id']}", headers=bearer(*ANA))).status_code == 204
    assert git.linked == {"painel": {}}
    assert (await client.get(URL, headers=bearer(*ANA))).json() == []
    async with db_sessions() as db:
        actions = (await db.execute(text("SELECT action FROM audit_events ORDER BY id"))).scalars().all()
    assert actions == ["project.repo_linked", "project.repo_unlinked"]


async def test_refusals(client, project, git, db_sessions):
    git.unreachable.add("dono/privado")
    unreachable = await client.post(
        URL, json={"url": "https://github.com/dono/privado"}, headers=bearer(*ANA)
    )
    assert (unreachable.status_code, unreachable.json()["code"]) == (422, "repo_unreachable")
    for url in (
        "https://gitlab.com/dono/x",
        "https://github.com/dono",
        "http://github.com/dono/x",
        "https://github.com/../x",
    ):
        bad = await client.post(URL, json={"url": url}, headers=bearer(*ANA))
        assert (bad.status_code, bad.json()["code"]) == (422, "invalid_request"), url
    git.down = True
    down = await client.post(URL, json={"url": "https://github.com/dono/x"}, headers=bearer(*ANA))
    assert down.status_code == 503
    assert (await client.get(URL, headers=bearer("caio", []))).status_code == 404
    async with db_sessions() as db:
        assert await db.scalar(text("SELECT count(*) FROM project_repos")) == 0


async def test_sync_reapplies_what_the_gateway_lacks(client, project, git, db_sessions):
    await client.post(URL, json={"url": "https://github.com/dono/a"}, headers=bearer(*ANA))
    await client.post(URL, json={"url": "https://github.com/dono/b", "mode": "read"}, headers=bearer(*ANA))
    git.linked = {"painel": {"dono/a": "read"}}  # the gateway lost one and changed another
    async with db_sessions() as db:
        assert await sync_repos(RepoRepository(db), git) == 2
        assert await sync_repos(RepoRepository(db), git) == 0
    assert git.linked == {"painel": {"dono/a": "read_write", "dono/b": "read"}}


def test_github_urls():
    assert repo_of("https://github.com/Dono-1/meu.repo") == "Dono-1/meu.repo"
    assert repo_of("https://github.com/dono/x.git/") == "dono/x"


async def test_the_client_speaks_the_gateway_s_api():
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path, request.headers["Authorization"], request.content))
        if request.url.path.endswith("/privado"):
            return httpx.Response(422, json={"error": "unreachable"})
        if request.method == "GET":
            return httpx.Response(200, json={"dono/a": "read"})
        return httpx.Response(204 if request.method == "DELETE" else 200, json={})

    client = GitGatewayClient("http://git-gateway:8083", "t", transport=httpx.MockTransport(handler))
    await client.link("painel", "dono/a", "read")
    assert await client.links("painel") == {"dono/a": "read"}
    await client.unlink("painel", "dono/a")
    with pytest.raises(GitGatewayError) as error:
        await client.link("painel", "dono/privado", "read")
    assert error.value.code == "unreachable"
    assert [(m, p, a) for m, p, a, _ in seen[:3]] == [
        ("PUT", "/v1/links/painel/dono/a", "Bearer t"),
        ("GET", "/v1/links/painel", "Bearer t"),
        ("DELETE", "/v1/links/painel/dono/a", "Bearer t"),
    ]
    assert seen[0][3] == b'{"mode":"read"}'
