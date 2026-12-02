"""JupyterHub's REST API (docs/INTEGRACOES.md, section 2), with the API's service token.

The person is created in the hub on first use (409 means it already exists). A named server per
project carries the user_options the INFRA jupyterhub_config.py validates and passes to
batchspawner: ide, cpus, hours, qos, account, internet (and reservation, begin when scheduled).
"""

from datetime import datetime
from typing import Any

import httpx

from app.integrations.jupyterhub.port import HubError, ServerStatus


def _time(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None


class HubClient:
    def __init__(self, api_url: str, token: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.http = httpx.AsyncClient(
            base_url=api_url.rstrip("/"),
            headers={"Authorization": f"token {token}"},
            timeout=httpx.Timeout(20.0, connect=5.0),
            transport=transport,
        )

    async def _ensure_user(self, user: str) -> None:
        response = await self.http.post(f"/users/{user}")
        if response.status_code not in (201, 409):
            raise HubError(f"hub: creating the user answered {response.status_code}")

    async def start(self, user: str, server: str, options: dict[str, Any]) -> None:
        await self._ensure_user(user)
        response = await self.http.post(f"/users/{user}/servers/{server}", json=options)
        # 201: started at once; 202: spawn pending (the job waits in Slurm's queue).
        if response.status_code not in (201, 202):
            raise HubError(f"hub: starting the server answered {response.status_code}")

    async def server(self, user: str, server: str) -> ServerStatus | None:
        response = await self.http.get(f"/users/{user}", params={"include_stopped_servers": "false"})
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise HubError(f"hub: reading the user answered {response.status_code}")
        raw = (response.json().get("servers") or {}).get(server)
        if raw is None:
            return None
        job_id = (raw.get("state") or {}).get("job_id")
        return ServerStatus(
            ready=bool(raw.get("ready")),
            pending=raw.get("pending"),
            url=raw.get("url"),
            last_activity=_time(raw.get("last_activity")),
            job_id=int(job_id) if job_id else None,
        )

    async def stop(self, user: str, server: str) -> None:
        response = await self.http.delete(f"/users/{user}/servers/{server}")
        if response.status_code not in (202, 204, 404):
            raise HubError(f"hub: stopping the server answered {response.status_code}")

    async def close(self) -> None:
        await self.http.aclose()
