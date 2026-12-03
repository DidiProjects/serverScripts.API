"""Encrypted projects' keys (roadmap 4.2 / 7.1): released to the node only for a live job of the
project, sent to the storage-gateway with every call, stored in OpenBao by the API alone."""

import hashlib
import hmac
import json

import httpx
import pytest
from sqlalchemy import text

from app.api.v1.internal.signature import get_internal_key
from app.integrations.openbao.client import KeyStoreError, OpenBaoKeyStore
from tests.conftest import bearer, storage_ready
from tests.test_sessions import ANA, ask

HMAC_KEY = bytes(range(32))


@pytest.fixture(autouse=True)
def internal_key(app):
    app.dependency_overrides[get_internal_key] = lambda: HMAC_KEY


def signed(payload: dict) -> tuple[bytes, dict[str, str]]:
    body = json.dumps(payload).encode()
    return body, {
        "Content-Type": "application/json",
        "X-Internal-Signature": "sha256=" + hmac.new(HMAC_KEY, body, hashlib.sha256).hexdigest(),
    }


async def ask_key(client, slug, job_id):
    body, headers = signed({"job_id": job_id})
    return await client.post(f"/internal/projects/{slug}/key", content=body, headers=headers)


async def test_the_key_goes_only_to_a_live_job_of_the_project(client, fakes, key_store, project, db_sessions):
    hub, slurm = fakes
    key = await key_store.create("painel")
    session = (await client.post("/v1/sessions", json=ask(), headers=bearer(*ANA))).json()
    job_id = hub.servers[("ana", "painel")].job_id
    # Before the API learned the job id: it asks the hub, and remembers.
    first = await ask_key(client, "painel", job_id)
    assert (first.status_code, first.json()) == (200, {"key": key})
    async with db_sessions() as db:
        assert await db.scalar(text("SELECT slurm_job_id FROM sessions")) == job_id
        audit = (
            await db.execute(text("SELECT action, details FROM audit_events WHERE action LIKE 'project.%'"))
        ).all()
    assert [a[0] for a in audit] == ["project.key_released"]
    assert key not in json.dumps([str(a) for a in audit])
    # Another job, another project, or a finished session: nothing.
    assert (await ask_key(client, "painel", job_id + 1)).status_code == 404
    assert (await ask_key(client, "outro", job_id)).status_code == 404
    await client.post(f"/v1/sessions/{session['id']}/end", headers=bearer(*ANA))
    slurm.set_state(job_id, "CANCELLED")
    await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))
    assert (await ask_key(client, "painel", job_id)).status_code == 404


async def test_an_unsigned_request_gets_nothing(client, fakes, key_store, project):
    await key_store.create("painel")
    reply = await client.post(
        "/internal/projects/painel/key", json={"job_id": 1}, headers={"X-Internal-Signature": "sha256=00"}
    )
    assert reply.status_code == 401


async def test_the_gateway_gets_the_project_s_key_with_every_call(
    client, storage, key_store, project, db_sessions
):
    storage.add_project("painel", {"ana": 10001})
    await storage_ready(db_sessions, "painel")
    key = await key_store.create("painel")
    await client.post("/v1/projects/painel/files/folders", json={"path": "dados"}, headers=bearer(*ANA))
    await client.get("/v1/projects/painel/files", headers=bearer(*ANA))
    assert storage.keys_seen == [key, key]


async def test_openbao_client_logs_in_reads_writes_once_and_destroys():
    calls = []
    store = {}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path, request.headers.get("X-Vault-Token")))
        if request.url.path == "/v1/auth/approle/login":
            assert json.loads(request.content) == {"role_id": "role", "secret_id": "secret"}
            return httpx.Response(200, json={"auth": {"client_token": "t-1", "lease_duration": 3600}})
        if request.method == "POST":
            body = json.loads(request.content)
            if request.url.path in store and body["options"]["cas"] == 0:
                return httpx.Response(400, json={"errors": ["check-and-set mismatch"]})
            store[request.url.path] = body["data"]["key"]
            return httpx.Response(200, json={"data": {"version": 1}})
        if request.method == "GET":
            if request.url.path not in store:
                return httpx.Response(404, json={"errors": []})
            return httpx.Response(200, json={"data": {"data": {"key": store[request.url.path]}}})
        store.pop(request.url.path.replace("/metadata/", "/data/"), None)
        return httpx.Response(204)

    keys = OpenBaoKeyStore("http://openbao:8200", "role", "secret", transport=httpx.MockTransport(handler))
    assert await keys.get("painel") is None
    key = await keys.create("painel")
    assert len(key) == 64 and await keys.get("painel") == key
    with pytest.raises(KeyStoreError):
        await keys.create("painel")
    await keys.destroy("painel")
    assert await keys.get("painel") is None
    assert [c for c in calls if c[1] == "/v1/auth/approle/login"] == [
        ("POST", "/v1/auth/approle/login", None)
    ]
    assert all(c[2] == "t-1" for c in calls if c[1] != "/v1/auth/approle/login")
    assert ("POST", "/v1/exec-keys/data/projects/painel", "t-1") in calls
    await keys.close()
