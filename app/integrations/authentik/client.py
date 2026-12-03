"""authentik's API (docs/INTEGRACOES.md, section 4). People are read; of groups, the API writes only
the mirror groups exec-proj-<slug> of its projects, which the node's sssd reads through the LDAP
provider. The token's account needs to view users and to add, change and delete groups."""

from typing import Any

import httpx

from app.integrations.authentik.port import AuthentikError, AuthentikGroup, AuthentikUser


class AuthentikClient:
    def __init__(self, base_url: str, token: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=httpx.Timeout(10.0, connect=5.0),
            transport=transport,
        )

    async def _call(self, method: str, path: str, ok: tuple[int, ...], **kwargs) -> httpx.Response:
        try:
            response = await self.http.request(method, path, **kwargs)
        except httpx.HTTPError as error:
            raise AuthentikError(f"authentik: {type(error).__name__}") from error
        if response.status_code not in ok:
            raise AuthentikError(f"authentik: {method} answered {response.status_code}")
        return response

    async def user(self, username: str) -> AuthentikUser | None:
        response = await self._call("GET", "/api/v3/core/users/", (200,), params={"username": username})
        for raw in response.json().get("results") or []:
            if raw.get("username") == username:
                return AuthentikUser(
                    pk=raw["pk"],
                    username=raw["username"],
                    name=raw.get("name") or None,
                    email=raw.get("email") or None,
                    is_active=raw.get("is_active", True),
                    attributes=raw.get("attributes") or {},
                )
        return None

    async def create_group(self, name: str, attributes: dict[str, Any]) -> AuthentikGroup:
        response = await self._call(
            "POST", "/api/v3/core/groups/", (201,), json={"name": name, "attributes": attributes}
        )
        body = response.json()
        return AuthentikGroup(name=body["name"], num_pk=body["num_pk"], attributes=attributes, pk=body["pk"])

    async def delete_group(self, group_pk: str) -> None:
        await self._call("DELETE", f"/api/v3/core/groups/{group_pk}/", (204, 404))

    async def add_user(self, group_pk: str, user_pk: int) -> None:
        await self._call("POST", f"/api/v3/core/groups/{group_pk}/add_user/", (204,), json={"pk": user_pk})

    async def remove_user(self, group_pk: str, user_pk: int) -> None:
        await self._call(
            "POST", f"/api/v3/core/groups/{group_pk}/remove_user/", (204, 404), json={"pk": user_pk}
        )

    async def group_users(self, group_pk: str) -> set[int] | None:
        response = await self._call("GET", f"/api/v3/core/groups/{group_pk}/", (200, 404))
        if response.status_code == 404:
            return None
        return {int(pk) for pk in response.json().get("users") or []}

    async def close(self) -> None:
        await self.http.aclose()
