"""Files (roadmap 2.1) through the storage-gateway fake: members only, as the person, no read, and
an audit without names."""

import json

import pytest
from sqlalchemy import text

from tests.conftest import bearer, storage_ready

ANA = ("ana", [])


@pytest.fixture
async def files_project(db_sessions, storage, project):
    storage.add_project("painel", {"ana": 10001, "bia": 10002})
    storage.created["painel"] = {"key": "k", "limit": 20 * 1024**3}
    await storage_ready(db_sessions, "painel")
    return storage


async def test_members_organize_files_as_themselves(client, files_project):
    storage = files_project
    assert (
        await client.post("/v1/projects/painel/files/folders", json={"path": "dados"}, headers=bearer(*ANA))
    ).status_code == 201
    assert (
        await client.post(
            "/v1/projects/painel/files/folders", json={"path": "dados/brutos"}, headers=bearer(*ANA)
        )
    ).status_code == 201
    listing = (
        await client.get("/v1/projects/painel/files", params={"path": "dados"}, headers=bearer(*ANA))
    ).json()
    assert [(i["name"], i["type"], i["modified_by"]) for i in listing["items"]] == [("brutos", "dir", "ana")]
    renamed = await client.post(
        "/v1/projects/painel/files/rename",
        json={"path": "dados/brutos", "new_name": "crus"},
        headers=bearer(*ANA),
    )
    assert renamed.status_code == 200
    moved = await client.post(
        "/v1/projects/painel/files/move", json={"paths": ["dados/crus"], "to": ""}, headers=bearer(*ANA)
    )
    assert moved.json() == {"count": 1}
    deleted = await client.post(
        "/v1/projects/painel/files/delete", json={"paths": ["crus"]}, headers=bearer(*ANA)
    )
    assert deleted.json() == {"count": 1}
    # Every operation on files runs as ana; only the measuring after a delete runs as no one.
    assert {(op, person) for op, _, person in storage.calls if person != "ana"} == {("quota", "")}


async def test_others_get_404_and_the_gateway_is_never_asked(client, files_project):
    storage = files_project
    for headers in (bearer("caio", []), bearer("caio", ["exec-proj-outro"])):
        response = await client.get("/v1/projects/painel/files", headers=headers)
        assert (response.status_code, response.json()["code"]) == (404, "not_found")
    assert storage.calls == []


async def test_a_new_project_is_preparing_until_its_folder_and_group_reach_the_vm(
    client, storage, project, db_sessions
):
    # No folder yet: the gateway is not asked.
    before = await client.get("/v1/projects/painel/files", headers=bearer(*ANA))
    assert (before.status_code, before.json()["code"]) == (409, "project_preparing")
    assert storage.calls == []
    # Folder made, but the VM's sssd does not see the member yet.
    storage.add_project("painel", {})
    await storage_ready(db_sessions, "painel")
    lagging = await client.get("/v1/projects/painel/files", headers=bearer(*ANA))
    assert (lagging.status_code, lagging.json()["code"]) == (409, "project_preparing")
    storage.members["painel"]["ana"] = 10001
    assert (await client.get("/v1/projects/painel/files", headers=bearer(*ANA))).status_code == 200


async def test_gateway_codes_become_the_api_s(client, files_project):
    await client.post("/v1/projects/painel/files/folders", json={"path": "dados"}, headers=bearer(*ANA))
    again = await client.post(
        "/v1/projects/painel/files/folders", json={"path": "dados"}, headers=bearer(*ANA)
    )
    assert (again.status_code, again.json()["code"]) == (409, "already_exists")
    escape = await client.post(
        "/v1/projects/painel/files/folders", json={"path": "../outro"}, headers=bearer(*ANA)
    )
    assert (escape.status_code, escape.json()["code"]) == (422, "invalid_path")
    missing = await client.get("/v1/projects/painel/files", params={"path": "nada"}, headers=bearer(*ANA))
    assert missing.status_code == 404


async def test_there_is_no_route_to_a_file_s_content(client, files_project):
    for path in (
        "/v1/projects/painel/files/dados.csv",
        "/v1/projects/painel/files/download",
        "/v1/projects/painel/files/content",
    ):
        assert (await client.get(path, headers=bearer(*ANA))).status_code in (404, 405)


async def test_the_audit_has_hashes_never_names(client, files_project, db_sessions):
    await client.post(
        "/v1/projects/painel/files/folders", json={"path": "salarios-2026"}, headers=bearer(*ANA)
    )
    await client.post(
        "/v1/projects/painel/files/delete", json={"paths": ["salarios-2026"]}, headers=bearer(*ANA)
    )
    async with db_sessions() as db:
        rows = (
            await db.execute(text("SELECT action, target_kind, target_ref, details FROM audit_events"))
        ).all()
    assert [r[0] for r in rows] == ["file.folder_created", "file.deleted"]
    assert all(r[1] == "file" and len(r[2]) == 64 for r in rows)
    assert "salarios" not in json.dumps([list(map(str, r)) for r in rows])


async def test_another_person_s_running_session_blocks_rename_move_delete_not_uploads(
    client, files_project, db_sessions
):
    await client.post("/v1/projects/painel/files/folders", json={"path": "dados"}, headers=bearer(*ANA))
    async with db_sessions() as db:
        await db.execute(
            text(
                "INSERT INTO sessions (project_id, person_id, ide, cpus, memory_mb, hours, mode, state,"
                " period, packages) SELECT p.id, pe.id, 'jupyter', 1, 2457, 1, 'asap', 'ready',"
                " tstzrange(now(), now() + interval '1 hour'), '{}' FROM projects p, people pe"
                " WHERE p.slug = 'painel' AND pe.username = 'bia'"
            )
        )
        await db.commit()
    for path, body in (
        ("rename", {"path": "dados", "new_name": "d2"}),
        ("move", {"paths": ["dados"], "to": ""}),
        ("delete", {"paths": ["dados"]}),
    ):
        refused = await client.post(f"/v1/projects/painel/files/{path}", json=body, headers=bearer(*ANA))
        assert (refused.status_code, refused.json()["code"], refused.json()["by"]) == (
            409,
            "project_in_use",
            "Bia",
        )
    # Folders and uploads go on; and the session's own person is not blocked by herself.
    assert (
        await client.post("/v1/projects/painel/files/folders", json={"path": "novos"}, headers=bearer(*ANA))
    ).status_code == 201
    bia = await client.post(
        "/v1/projects/painel/files/rename",
        json={"path": "novos", "new_name": "n2"},
        headers=bearer("bia", ANA[1]),
    )
    assert bia.status_code == 200


async def test_a_delete_measures_the_project_again_and_says_so(client, files_project, db_sessions):
    storage = files_project
    storage.files["painel"]["dados.csv"] = {"type": "file", "size": 4096, "mtime": 0, "uid": 10001}
    async with db_sessions() as db:
        await db.execute(text("UPDATE projects SET used_bytes = 4096 WHERE slug = 'painel'"))
        await db.commit()

    deleted = await client.post(
        "/v1/projects/painel/files/delete", json={"paths": ["dados.csv"]}, headers=bearer(*ANA)
    )

    assert deleted.status_code == 200
    async with db_sessions() as db:
        used = await db.scalar(text("SELECT used_bytes FROM projects WHERE slug = 'painel'"))
        events = (await db.execute(text("SELECT audience, type, payload FROM events_outbox"))).all()
    assert used == 0
    assert [(e.type, e.payload) for e in events] == [
        ("project.usage_changed", {"project": "painel", "used": 0, "quota": 21474836480})
    ]
    assert events[0].audience == {"project": "painel", "admin": True}


async def test_a_delete_stands_when_the_measure_fails(client, files_project, db_sessions):
    storage = files_project
    storage.files["painel"]["dados.csv"] = {"type": "file", "size": 4096, "mtime": 0, "uid": 10001}
    original = storage.platform

    async def broken(op, project, key=None, **fields):
        storage.fail_next = "io_error"
        return await original(op, project, key, **fields)

    storage.platform = broken
    deleted = await client.post(
        "/v1/projects/painel/files/delete", json={"paths": ["dados.csv"]}, headers=bearer(*ANA)
    )
    assert deleted.json() == {"count": 1}
    assert "dados.csv" not in storage.files["painel"]
