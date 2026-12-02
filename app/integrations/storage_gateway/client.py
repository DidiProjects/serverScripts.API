"""The storage-gateway over its Unix socket (INFRA services/storage-gateway, roadmap 4.1)."""

from typing import Any

import httpx

from app.integrations.storage_gateway.port import GatewayRefused


def _key(key: str | None) -> dict[str, str]:
    """An encrypted project's key, which the gateway opens the project with for this call only."""
    return {"X-Project-Key": key} if key else {}


class StorageGatewayClient:
    def __init__(self, socket_path: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.http = httpx.AsyncClient(
            base_url="http://storage-gateway",
            transport=transport or httpx.AsyncHTTPTransport(uds=socket_path),
            timeout=httpx.Timeout(120.0, connect=5.0),
        )

    @staticmethod
    def _reply(response: httpx.Response) -> dict[str, Any]:
        try:
            body = response.json()
        except ValueError:
            raise GatewayRefused("io_error") from None
        if not body.get("ok"):
            raise GatewayRefused(str(body.get("error", "io_error")))
        return body

    async def call(
        self, op: str, project: str, person: str, key: str | None = None, **fields: Any
    ) -> dict[str, Any]:
        response = await self.http.post(
            f"/v1/{op}", json={"project": project, "person": person, **fields}, headers=_key(key)
        )
        return self._reply(response)

    async def append(
        self, project: str, person: str, upload_id: str, offset: int, data: bytes, key: str | None = None
    ) -> int:
        response = await self.http.post(
            "/v1/upload_append",
            params={"project": project, "person": person, "upload_id": upload_id, "offset": offset},
            content=data,
            headers=_key(key),
        )
        return int(self._reply(response)["offset"])

    async def platform(self, op: str, project: str, key: str | None = None, **fields: Any) -> dict[str, Any]:
        response = await self.http.post(f"/v1/{op}", json={"project": project, **fields}, headers=_key(key))
        return self._reply(response)

    async def close(self) -> None:
        await self.http.aclose()
