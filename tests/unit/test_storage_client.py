"""The storage-gateway client speaks the gateway's protocol (INFRA services/storage-gateway)."""

import json

import httpx
import pytest

from app.integrations.storage_gateway.client import StorageGatewayClient
from app.integrations.storage_gateway.port import GatewayRefused


async def test_operations_carry_project_and_person_and_errors_raise_their_code():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/v1/upload_append":
            return httpx.Response(200, json={"ok": True, "offset": 11})
        body = json.loads(request.content)
        if body.get("path") == "../x":
            return httpx.Response(422, json={"ok": False, "error": "invalid_path"})
        return httpx.Response(200, json={"ok": True, "entries": []})

    client = StorageGatewayClient("/unused", transport=httpx.MockTransport(handler))
    assert await client.call("list", "painel", "ana", path="dados") == {"ok": True, "entries": []}
    assert json.loads(seen[0].content) == {"project": "painel", "person": "ana", "path": "dados"}
    with pytest.raises(GatewayRefused) as refused:
        await client.call("mkdir", "painel", "ana", path="../x")
    assert refused.value.code == "invalid_path"
    assert await client.append("painel", "ana", "u-1", 5, b"abcdef") == 11
    assert dict(seen[-1].url.params) == {
        "project": "painel",
        "person": "ana",
        "upload_id": "u-1",
        "offset": "5",
    }
    assert seen[-1].content == b"abcdef"
    await client.close()
