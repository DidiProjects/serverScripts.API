"""OpenBao (docs/INTEGRACOES.md, section 5): each project's gocryptfs key, in a KV v2 engine,
read and written by the API alone through its AppRole (decision of 2026-11-27).

    exec-keys/data/projects/<slug>   {"key": "<64 hex>"}

The client token from the AppRole login is kept until shortly before its lease ends. Keys are
never logged, and errors name the operation only.
"""

import secrets
import time
from typing import Protocol

import httpx

MOUNT = "exec-keys"
REFRESH_BEFORE = 60


class KeyStoreError(Exception):
    pass


class KeyStore(Protocol):
    async def get(self, slug: str) -> str | None: ...

    async def create(self, slug: str) -> str:
        """A new random key for a new project; refuses if one exists."""
        ...

    async def destroy(self, slug: str) -> None:
        """Every version of the project's key: closing a project makes its ciphertext unreadable."""
        ...


class OpenBaoKeyStore:
    def __init__(
        self,
        addr: str,
        role_id: str,
        secret_id: str,
        transport: httpx.AsyncBaseTransport | None = None,
        prefix: str = "projects",
    ):
        # kv/projects/<slug> (projects' keys) or kv/clients/<id> (services' callback secrets).
        self.prefix = prefix
        self.role_id = role_id
        self.secret_id = secret_id
        self.http = httpx.AsyncClient(
            base_url=addr.rstrip("/"), timeout=httpx.Timeout(10.0), transport=transport
        )
        self._token: str | None = None
        self._expires = 0.0

    async def _auth(self) -> dict[str, str]:
        if self._token is None or self._expires - REFRESH_BEFORE < time.monotonic():
            response = await self.http.post(
                "/v1/auth/approle/login", json={"role_id": self.role_id, "secret_id": self.secret_id}
            )
            if response.status_code != 200:
                raise KeyStoreError(f"openbao login answered {response.status_code}")
            auth = response.json()["auth"]
            self._token = auth["client_token"]
            self._expires = time.monotonic() + int(auth.get("lease_duration") or 300)
        return {"X-Vault-Token": self._token}

    def _path(self, kind: str, slug: str) -> str:
        return f"/v1/{MOUNT}/{kind}/{self.prefix}/{slug}"

    async def get(self, slug: str) -> str | None:
        response = await self.http.get(self._path("data", slug), headers=await self._auth())
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise KeyStoreError(f"openbao read answered {response.status_code}")
        return response.json()["data"]["data"]["key"]

    async def create(self, slug: str) -> str:
        key = secrets.token_hex(32)
        # cas 0: written only if the project has no key yet, so a key is never replaced.
        response = await self.http.post(
            self._path("data", slug),
            json={"options": {"cas": 0}, "data": {"key": key}},
            headers=await self._auth(),
        )
        if response.status_code != 200:
            raise KeyStoreError(f"openbao write answered {response.status_code}")
        return key

    async def destroy(self, slug: str) -> None:
        response = await self.http.delete(self._path("metadata", slug), headers=await self._auth())
        if response.status_code not in (204, 404):
            raise KeyStoreError(f"openbao destroy answered {response.status_code}")

    async def close(self) -> None:
        await self.http.aclose()
