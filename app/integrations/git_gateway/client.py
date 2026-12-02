"""The git-gateway's admin API (INFRA 3.3, docs/INTEGRACOES.md section 6), with its bearer token."""

import httpx

from app.integrations.git_gateway.port import GitGatewayError, Mode


class GitGatewayClient:
    def __init__(self, base_url: str, token: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {token}"},
            timeout=httpx.Timeout(30.0, connect=5.0),
            transport=transport,
        )

    async def _call(self, method: str, path: str, json=None) -> httpx.Response:
        try:
            response = await self.http.request(method, path, json=json)
        except httpx.HTTPError:
            raise GitGatewayError("unavailable") from None
        if response.status_code >= 400 and response.status_code != 404:
            try:
                code = response.json().get("error") or "error"
            except ValueError:
                code = "error"
            raise GitGatewayError(str(code))
        return response

    async def link(self, project: str, repo: str, mode: Mode) -> None:
        response = await self._call("PUT", f"/v1/links/{project}/{repo}", json={"mode": mode})
        if response.status_code == 404:
            raise GitGatewayError("not_found")

    async def unlink(self, project: str, repo: str) -> None:
        await self._call("DELETE", f"/v1/links/{project}/{repo}")

    async def links(self, project: str) -> dict[str, str]:
        response = await self._call("GET", f"/v1/links/{project}")
        return {} if response.status_code == 404 else dict(response.json())

    async def close(self) -> None:
        await self.http.aclose()
