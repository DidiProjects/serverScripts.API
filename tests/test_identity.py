"""Identity (roadmap 1.1): tokens of the people's provider, membership by group, admin with MFA,
and GET /v1/me."""

import time

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from app.api.v1.dependencies import Admin, MemberProject
from tests.conftest import ADMIN_GROUP, AUDIENCE, ISSUER, KEY, add_project, bearer, token


def add_test_routes(app):
    @app.get("/test/projects/{slug}")
    async def project(project: MemberProject):
        return {"slug": project.slug}

    @app.get("/test/admin")
    async def admin(person: Admin):
        return {"admin": person.username}


async def test_me_lists_the_person_s_active_projects_and_limits(client, db_sessions):
    await add_project(db_sessions, "painel-vendas", "Painel de vendas regional", members=3)
    await add_project(db_sessions, "arquivo-morto", "Arquivo morto", state="closed")
    await add_project(db_sessions, "alheio", "De outra pessoa")
    groups = ["exec-proj-painel-vendas", "exec-proj-arquivo-morto", "exec-proj-fantasma", "outro-grupo"]
    response = await client.get("/v1/me", headers=bearer("marina", groups))
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["username"], body["display_name"], body["is_admin"]) == ("marina", "Marina", False)
    assert body["projects"] == [
        {"slug": "painel-vendas", "name": "Painel de vendas regional", "kind": "team", "members": 3}
    ]
    assert body["limits"] == {
        "cpus": [1, 8],
        "cpus_default": 2,
        "memory_mb_per_cpu": 2457,
        "hours": [1, 12],
        "duration": ["PT1H", "PT12H"],
        "duration_default": "PT4H",
        "concurrent_sessions": 2,
        "weekly_scheduled_hours": 40,
    }


async def test_admin_flag_comes_from_the_group(client):
    response = await client.get("/v1/me", headers=bearer("ana", [ADMIN_GROUP]))
    assert response.json()["is_admin"] is True


async def test_no_token_or_a_bad_one_is_401(client):
    assert (await client.get("/v1/me")).status_code == 401
    assert (await client.get("/v1/me", headers={"Authorization": "Bearer nope"})).status_code == 401
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    forged = {"Authorization": f"Bearer {token('marina', key=other_key)}"}
    assert (await client.get("/v1/me", headers=forged)).status_code == 401
    for claims in ({"aud": "other"}, {"iss": "https://elsewhere/"}, {"exp": int(time.time()) - 600}):
        response = await client.get(
            "/v1/me", headers={"Authorization": f"Bearer {token('marina', **claims)}"}
        )
        assert (response.status_code, response.json()["code"]) == (401, "unauthorized"), claims


async def test_token_without_username_is_401(client):
    now = int(time.time())
    raw = jwt.encode(
        {"iss": ISSUER, "aud": AUDIENCE, "sub": "x", "iat": now, "exp": now + 60}, KEY, algorithm="RS256"
    )
    assert (await client.get("/v1/me", headers={"Authorization": f"Bearer {raw}"})).status_code == 401


async def test_unsigned_token_is_401(client):
    now = int(time.time())
    raw = jwt.encode(
        {
            "iss": ISSUER,
            "aud": AUDIENCE,
            "sub": "x",
            "iat": now,
            "exp": now + 60,
            "preferred_username": "marina",
        },
        None,
        algorithm="none",
    )
    assert (await client.get("/v1/me", headers={"Authorization": f"Bearer {raw}"})).status_code == 401


async def test_member_reaches_the_project_others_get_the_same_404(app, client, db_sessions):
    add_test_routes(app)
    await add_project(db_sessions, "painel-vendas")
    await add_project(db_sessions, "fechado", state="closed")
    ok = await client.get(
        "/test/projects/painel-vendas", headers=bearer("marina", ["exec-proj-painel-vendas"])
    )
    assert ok.json() == {"slug": "painel-vendas"}
    not_member = await client.get("/test/projects/painel-vendas", headers=bearer("bruno", []))
    missing = await client.get("/test/projects/nao-existe", headers=bearer("bruno", ["exec-proj-nao-existe"]))
    closed = await client.get("/test/projects/fechado", headers=bearer("bruno", ["exec-proj-fechado"]))
    for response in (not_member, missing, closed):
        assert (response.status_code, response.json()["code"]) == (404, "not_found")
    # Same answer, so a caller cannot tell an existing project from a missing one.
    assert not_member.json()["title"] == missing.json()["title"]


async def test_admin_needs_the_group_and_a_second_factor(app, client):
    add_test_routes(app)
    assert (
        await client.get("/test/admin", headers=bearer("ana", [ADMIN_GROUP], mfa=True))
    ).status_code == 200
    without_mfa = await client.get("/test/admin", headers=bearer("ana", [ADMIN_GROUP], mfa=False))
    assert (without_mfa.status_code, without_mfa.json()["code"]) == (403, "forbidden")
    assert (await client.get("/test/admin", headers=bearer("marina", [], mfa=True))).status_code == 403


async def test_access_log_names_the_person(client, caplog):
    import logging

    with caplog.at_level(logging.INFO, logger="app.access"):
        logging.getLogger("app").propagate = True
        try:
            await client.get("/v1/me", headers=bearer("marina", []))
        finally:
            logging.getLogger("app").propagate = False
    access = [r for r in caplog.records if r.name == "app.access"]
    assert access[-1].principal == "marina"
