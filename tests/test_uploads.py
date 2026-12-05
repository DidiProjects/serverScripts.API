"""Uploads with tus 1.0 (roadmap 2.2) through the storage-gateway fake."""

import base64
import json

import pytest
from sqlalchemy import text

from tests.conftest import bearer

ANA = bearer("ana", [])
BIA = bearer("bia", [])
TUS = {"Tus-Resumable": "1.0.0"}


def meta(path: str) -> str:
    return "path " + base64.b64encode(path.encode()).decode()


@pytest.fixture
async def files_project(db_sessions, storage, project):
    storage.add_project("painel", {"ana": 10001, "bia": 10002})
    storage.created["painel"] = {"key": "k", "limit": 20 * 1024**3}
    return storage


async def create(client, length, path, headers=ANA):
    return await client.post(
        "/v1/projects/painel/uploads",
        headers={**headers, **TUS, "Upload-Length": str(length), "Upload-Metadata": meta(path)},
    )


async def patch(client, location, offset, data, headers=ANA):
    return await client.patch(
        location,
        content=data,
        headers={
            **headers,
            **TUS,
            "Upload-Offset": str(offset),
            "Content-Type": "application/offset+octet-stream",
        },
    )


async def test_an_upload_resumes_and_lands_in_place(client, files_project, db_sessions):
    storage = files_project
    created = await create(client, 10, "salarios-2026.xlsx")
    assert created.status_code == 201
    location = created.headers["Location"]
    assert (await patch(client, location, 0, b"01234")).headers["Upload-Offset"] == "5"
    # A dropped connection: the client asks where it stopped.
    head = await client.head(location, headers={**ANA, **TUS})
    assert (head.headers["Upload-Offset"], head.headers["Upload-Length"]) == ("5", "10")
    stale = await patch(client, location, 2, b"xx")
    assert (stale.status_code, stale.json()["code"]) == (409, "offset_mismatch")
    done = await patch(client, location, 5, b"56789")
    assert (done.status_code, done.headers["Upload-Offset"]) == (204, "10")
    assert storage.files["painel"]["salarios-2026.xlsx"]["size"] == 10
    async with db_sessions() as db:
        audit = (
            await db.execute(text("SELECT action, target_ref, size_bytes, details FROM audit_events"))
        ).all()
        left = await db.scalar(text("SELECT count(*) FROM uploads"))
        used = await db.scalar(text("SELECT used_bytes FROM projects WHERE slug = 'painel'"))
    assert [(a[0], a[2]) for a in audit] == [("file.uploaded", 10)]
    assert "salarios" not in json.dumps([list(map(str, a)) for a in audit])
    # What the quota counts (the gateway's `quota`), the same number the worker keeps.
    assert (left, used) == (0, 10)
    assert ("quota", "painel", "") in storage.calls


async def test_the_database_never_holds_the_name(client, files_project, db_sessions):
    await create(client, 4, "relatorio.pdf")
    async with db_sessions() as db:
        row = (await db.execute(text("SELECT * FROM uploads"))).mappings().one()
    assert "relatorio" not in json.dumps({k: str(v) for k, v in row.items()})


async def test_quota_is_checked_before_any_byte(client, files_project, db_sessions):
    async with db_sessions() as db:
        await db.execute(text("UPDATE projects SET quota_bytes = 100, used_bytes = 60 WHERE slug = 'painel'"))
        await db.commit()
    assert (await create(client, 30, "a.bin")).status_code == 201
    over = await create(client, 20, "b.bin")  # 60 used + 30 promised + 20 > 100
    assert (over.status_code, over.json()["code"]) == (413, "quota_exceeded")
    assert len(files_project.uploads) == 1


async def test_only_the_uploader_continues_and_a_taken_name_fails_at_creation(client, files_project):
    location = (await create(client, 3, "x.txt")).headers["Location"]
    assert (await patch(client, location, 0, b"abc", headers=BIA)).status_code == 404
    assert (await client.head(location, headers={**bearer("caio", []), **TUS})).status_code == 404
    await patch(client, location, 0, b"abc")
    taken = await create(client, 1, "x.txt")
    assert (taken.status_code, taken.json()["code"]) == (409, "already_exists")


async def test_bad_requests(client, files_project):
    missing = await client.post("/v1/projects/painel/uploads", headers={**ANA, **TUS, "Upload-Length": "3"})
    assert missing.status_code == 422
    location = (await create(client, 3, "y.txt")).headers["Location"]
    wrong_type = await client.patch(location, content=b"abc", headers={**ANA, **TUS, "Upload-Offset": "0"})
    assert wrong_type.status_code == 422
    too_long = await patch(client, location, 0, b"abcd")
    assert too_long.status_code == 422


async def test_abort_frees_it(client, files_project, db_sessions):
    location = (await create(client, 3, "z.txt")).headers["Location"]
    assert (await client.delete(location, headers={**ANA, **TUS})).status_code == 204
    assert files_project.uploads == {}
    assert (await client.head(location, headers={**ANA, **TUS})).status_code == 404


async def test_capabilities(client):
    reply = await client.options("/v1/projects/painel/uploads")
    assert reply.headers["Tus-Version"] == "1.0.0"
    assert "creation" in reply.headers["Tus-Extension"]
