"""Projects made in the platform (decided 2026-12-03): create, invite by e-mail, accept, revoke,
leave, the admin removing members, the per-person limit and a closed name coming back."""

import hashlib
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from app.integrations.authentik.port import AuthentikUser
from tests.conftest import ADMIN_GROUP, bearer

MARINA = AuthentikUser(pk=1, username="marina", name="Marina", email="marina@example.org")
BRUNO = AuthentikUser(pk=2, username="bruno", name="Bruno", email="bruno@example.org")
CAIO = AuthentikUser(pk=3, username="caio", name="Caio", email="caio@example.org")


@pytest.fixture
def people(authentik, fakes, mailer):
    authentik.users.update({u.username: u for u in (MARINA, BRUNO, CAIO)})
    return fakes[1]


async def create(client, name="Painel de Vendas", who="marina"):
    return await client.post("/v1/projects", json={"name": name}, headers=bearer(who))


async def invite(client, slug, email="bruno@example.org", who="marina"):
    return await client.post(f"/v1/projects/{slug}/invitations", json={"email": email}, headers=bearer(who))


def token_of(link: str) -> str:
    assert link.startswith("https://web.test/scripts/convite#")
    return link.split("#", 1)[1]


async def scalar(db_sessions, sql, **params):
    async with db_sessions() as db:
        return await db.scalar(text(sql), params)


async def test_a_person_creates_a_project_and_is_its_first_member(client, people, authentik, db_sessions):
    response = await create(client)
    assert response.status_code == 201, response.text
    assert response.json() == {"slug": "painel-de-vendas", "name": "Painel de Vendas"}
    group = authentik.named("exec-proj-painel-de-vendas")
    assert group.attributes == {"name": "Painel de Vendas"} and authentik.members[group.pk] == {MARINA.pk}
    assert people.accounts["proj-painel-de-vendas"] == {"marina"}
    me = (await client.get("/v1/me", headers=bearer("marina"))).json()
    assert me["projects"] == [
        {"slug": "painel-de-vendas", "name": "Painel de Vendas", "kind": "individual", "members": 1}
    ]
    assert await scalar(db_sessions, "SELECT gid FROM projects") == 20000 + group.num_pk
    assert await scalar(db_sessions, "SELECT uid FROM people WHERE username = 'marina'") == 10001
    assert (
        await scalar(db_sessions, "SELECT count(*) FROM audit_events WHERE action = 'project.created'") == 1
    )
    # The same name again gets its own folder name.
    assert (await create(client)).json()["slug"] == "painel-de-vendas-2"


async def test_names_are_checked_and_each_person_has_a_limit(client, people, db_sessions):
    assert (await create(client, name=" ")).status_code == 422

    async def limit(value: str) -> None:
        async with db_sessions() as db:
            await db.execute(
                text(
                    "UPDATE admin_settings SET value = CAST(:v AS jsonb) WHERE key = 'project.max_per_person'"
                ),
                {"v": value},
            )
            await db.commit()

    await limit("2")
    try:
        assert (await create(client, "Um")).status_code == 201
        assert (await create(client, "Dois")).status_code == 201
        third = await create(client, "Três")
        assert (third.status_code, third.json()["code"], third.json()["limit"]) == (422, "project_limit", 2)
    finally:
        await limit("3")


async def test_unknown_account_or_authentik_down_leaves_nothing(client, people, authentik, db_sessions):
    stranger = await create(client, who="desconhecida")
    assert (stranger.status_code, stranger.json()["code"]) == (403, "forbidden")
    authentik.fail = True
    down = await create(client)
    assert (down.status_code, down.json()["code"]) == (503, "platform_unavailable")
    assert await scalar(db_sessions, "SELECT count(*) FROM projects") == 0
    assert authentik.groups == {}


async def test_invite_accept_and_the_link_works_once(client, people, authentik, mailer, db_sessions):
    slug = (await create(client)).json()["slug"]
    sent = await invite(client, slug, email=" Bruno@Example.org ")
    assert sent.status_code == 201, sent.text
    body = sent.json()
    assert (body["email"], body["invited_by"]) == ("bruno@example.org", "Marina")
    token = token_of(body["link"])
    # The e-mail carries the link; the database only the token's hash.
    to, subject, message = mailer.sent[-1][:3]
    assert to == "bruno@example.org" and "Painel de Vendas" in subject and body["link"] in message
    stored = await scalar(db_sessions, "SELECT token_hash FROM project_invitations")
    assert stored == hashlib.sha256(token.encode()).hexdigest() and token not in stored
    listed = (await client.get(f"/v1/projects/{slug}/invitations", headers=bearer("marina"))).json()
    assert [i["email"] for i in listed] == ["bruno@example.org"] and "link" not in listed[0]

    # Only the invited e-mail's account can use it.
    other = await client.post("/v1/invitations/accept", json={"token": token}, headers=bearer("caio"))
    assert (other.status_code, other.json()["code"]) == (403, "invitation_other_email")
    preview = await client.post("/v1/invitations/preview", json={"token": token}, headers=bearer("bruno"))
    assert preview.status_code == 200
    assert (preview.json()["project"], preview.json()["invited_by"], preview.json()["members"]) == (
        "Painel de Vendas",
        "Marina",
        1,
    )
    accepted = await client.post("/v1/invitations/accept", json={"token": token}, headers=bearer("bruno"))
    assert accepted.status_code == 200, accepted.text
    assert accepted.json() == {"slug": slug, "name": "Painel de Vendas"}
    assert authentik.members[authentik.named(f"exec-proj-{slug}").pk] == {MARINA.pk, BRUNO.pk}
    assert people.accounts[f"proj-{slug}"] == {"marina", "bruno"}
    detail = (await client.get(f"/v1/projects/{slug}", headers=bearer("bruno"))).json()
    assert detail["kind"] == "team" and len(detail["members"]) == 2

    again = await client.post("/v1/invitations/accept", json={"token": token}, headers=bearer("bruno"))
    assert (again.status_code, again.json()["code"]) == (404, "invitation_invalid")
    made_up = await client.post("/v1/invitations/accept", json={"token": "x" * 43}, headers=bearer("bruno"))
    assert made_up.json()["code"] == "invitation_invalid"
    # Already a member: no second invitation.
    assert (await invite(client, slug)).status_code == 422


async def test_revoked_and_expired_invitations_do_not_open_the_project(client, people, db_sessions):
    slug = (await create(client)).json()["slug"]
    first = (await invite(client, slug)).json()
    assert (await invite(client, slug)).status_code == 422  # one pending per e-mail
    revoked = await client.delete(f"/v1/projects/{slug}/invitations/{first['id']}", headers=bearer("marina"))
    assert revoked.status_code == 204
    use = await client.post(
        "/v1/invitations/accept", json={"token": token_of(first["link"])}, headers=bearer("bruno")
    )
    assert use.json()["code"] == "invitation_invalid"

    second = (await invite(client, slug)).json()
    async with db_sessions() as db:
        await db.execute(
            text("UPDATE project_invitations SET expires_at = :past WHERE id = :id"),
            {"past": datetime.now(UTC) - timedelta(minutes=1), "id": second["id"]},
        )
        await db.commit()
    late = await client.post(
        "/v1/invitations/accept", json={"token": token_of(second["link"])}, headers=bearer("bruno")
    )
    assert late.json()["code"] == "invitation_invalid"
    assert (await invite(client, slug, email="sem-arroba")).status_code == 422
    # Outsiders cannot list or revoke a project's invitations.
    assert (await client.get(f"/v1/projects/{slug}/invitations", headers=bearer("caio"))).status_code == 404


async def test_leaving_and_the_admin_removing_members(client, people, authentik):
    slug = (await create(client)).json()["slug"]
    for user in (BRUNO, CAIO):
        link = (await invite(client, slug, email=user.email)).json()["link"]
        assert (
            await client.post(
                "/v1/invitations/accept", json={"token": token_of(link)}, headers=bearer(user.username)
            )
        ).status_code == 200
    group = authentik.named(f"exec-proj-{slug}").pk

    assert (await client.post(f"/v1/projects/{slug}/leave", headers=bearer("caio"))).status_code == 204
    assert authentik.members[group] == {MARINA.pk, BRUNO.pk}
    assert (await client.get(f"/v1/projects/{slug}", headers=bearer("caio"))).status_code == 404

    url = f"/v1/admin/projects/{slug}/members/bruno"
    assert (await client.delete(url, headers=bearer("ana", [ADMIN_GROUP]))).status_code == 403  # no MFA
    assert (await client.delete(url, headers=bearer("marina"))).status_code == 403
    assert (await client.delete(url, headers=bearer("ana", [ADMIN_GROUP], mfa=True))).status_code == 204
    assert authentik.members[group] == {MARINA.pk}
    admin_view = (
        await client.get("/v1/admin/projects", headers=bearer("ana", [ADMIN_GROUP], mfa=True))
    ).json()
    assert [p["people"] for p in admin_view] == [[{"username": "marina", "display_name": "Marina"}]]

    # The last member closes the project instead.
    last = await client.post(f"/v1/projects/{slug}/leave", headers=bearer("marina"))
    assert (last.status_code, last.json()["code"]) == (422, "invalid_request")
    by_admin = await client.delete(
        f"/v1/admin/projects/{slug}/members/marina", headers=bearer("ana", [ADMIN_GROUP], mfa=True)
    )
    assert by_admin.status_code == 422


async def test_a_session_keeps_its_person_in_the_project(client, people):
    slug = (await create(client)).json()["slug"]
    link = (await invite(client, slug)).json()["link"]
    await client.post("/v1/invitations/accept", json={"token": token_of(link)}, headers=bearer("bruno"))
    asked = await client.post(
        "/v1/sessions",
        json={"project": slug, "ide": "jupyter", "cpus": 1, "hours": 1},
        headers=bearer("bruno"),
    )
    assert asked.status_code == 201, asked.text
    leave = await client.post(f"/v1/projects/{slug}/leave", headers=bearer("bruno"))
    assert (leave.status_code, leave.json()["code"]) == (409, "project_in_use")


async def test_a_closed_project_frees_its_name_and_its_group(client, people, authentik, storage, key_store):
    slug = (await create(client)).json()["slug"]
    storage.created[slug] = {"key": "k", "limit": 1}
    key_store.keys[slug] = "k"
    pending = (await invite(client, slug)).json()
    closed = await client.request(
        "DELETE", f"/v1/projects/{slug}", json={"confirm": slug}, headers=bearer("marina")
    )
    assert closed.json()["state"] == "closed"
    assert authentik.named(f"exec-proj-{slug}") is None
    late = await client.post(
        "/v1/invitations/accept", json={"token": token_of(pending["link"])}, headers=bearer("bruno")
    )
    assert late.json()["code"] == "invitation_invalid"
    again = await create(client)
    assert (again.status_code, again.json()["slug"]) == (201, slug)


async def test_invite_by_username_shows_in_the_inbox_for_two_days(client, people, authentik, db_sessions):
    slug = (await create(client)).json()["slug"]
    unknown = await client.post(
        f"/v1/projects/{slug}/invitations", json={"username": "ninguem"}, headers=bearer("marina")
    )
    assert (unknown.status_code, unknown.json()["fields"]) == (422, {"username": "unknown"})
    sent = await client.post(
        f"/v1/projects/{slug}/invitations", json={"username": "bruno"}, headers=bearer("marina")
    )
    assert sent.status_code == 201, sent.text
    body = sent.json()
    assert (body["username"], body["email"], body["link"]) == ("bruno", None, None)
    left = datetime.fromisoformat(body["expires_at"]) - datetime.now(UTC)
    assert timedelta(days=1, hours=23) < left <= timedelta(days=2)

    inbox = (await client.get("/v1/invitations", headers=bearer("bruno"))).json()
    assert [(i["project"], i["invited_by"]) for i in inbox] == [("Painel de Vendas", "Marina")]
    assert (await client.get("/v1/invitations", headers=bearer("caio"))).json() == []
    # Only its person answers it.
    other = await client.post(f"/v1/invitations/{inbox[0]['id']}/accept", headers=bearer("caio"))
    assert (other.status_code, other.json()["code"]) == (404, "invitation_invalid")

    declined = await client.post(f"/v1/invitations/{inbox[0]['id']}/decline", headers=bearer("bruno"))
    assert declined.status_code == 204
    assert (await client.get("/v1/invitations", headers=bearer("bruno"))).json() == []
    again = await client.post(f"/v1/invitations/{inbox[0]['id']}/accept", headers=bearer("bruno"))
    assert again.json()["code"] == "invitation_invalid"

    await client.post(
        f"/v1/projects/{slug}/invitations", json={"username": "bruno"}, headers=bearer("marina")
    )
    second = (await client.get("/v1/invitations", headers=bearer("bruno"))).json()[0]
    joined = await client.post(f"/v1/invitations/{second['id']}/accept", headers=bearer("bruno"))
    assert joined.json() == {"slug": slug, "name": "Painel de Vendas"}
    assert authentik.members[authentik.named(f"exec-proj-{slug}").pk] == {MARINA.pk, BRUNO.pk}
    member = await client.post(
        f"/v1/projects/{slug}/invitations", json={"username": "bruno"}, headers=bearer("marina")
    )
    assert member.json()["fields"] == {"username": "member"}


async def test_an_expired_username_invitation_is_gone(client, people, db_sessions):
    slug = (await create(client)).json()["slug"]
    await client.post(
        f"/v1/projects/{slug}/invitations", json={"username": "bruno"}, headers=bearer("marina")
    )
    async with db_sessions() as db:
        await db.execute(
            text("UPDATE project_invitations SET expires_at = :past"),
            {"past": datetime.now(UTC) - timedelta(seconds=1)},
        )
        await db.commit()
    assert (await client.get("/v1/invitations", headers=bearer("bruno"))).json() == []
    pending = (await client.get(f"/v1/projects/{slug}/invitations", headers=bearer("marina"))).json()
    assert pending == []


async def test_an_e_mail_invitation_also_waits_in_the_inbox(client, people):
    slug = (await create(client)).json()["slug"]
    await invite(client, slug)
    inbox = (await client.get("/v1/invitations", headers=bearer("bruno"))).json()
    assert len(inbox) == 1
    assert (
        await client.post(f"/v1/invitations/{inbox[0]['id']}/accept", headers=bearer("bruno"))
    ).status_code == 200
    assert (
        await client.post("/v1/projects/x/invitations", json={}, headers=bearer("marina"))
    ).status_code == 404
    both = await client.post(
        f"/v1/projects/{slug}/invitations",
        json={"email": "a@b.co", "username": "caio"},
        headers=bearer("marina"),
    )
    assert both.status_code == 422
