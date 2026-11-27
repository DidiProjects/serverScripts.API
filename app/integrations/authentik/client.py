"""authentik's API with a read-only token (docs/INTEGRACOES.md, section 4): groups and their
members, for sync_members. Never writes: people and groups are managed in authentik."""

import httpx

from app.integrations.authentik.port import AuthentikGroup, AuthentikUser

PAGE_SIZE = 100


class AuthentikClient:
    def __init__(self, base_url: str, token: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=httpx.Timeout(10.0, connect=5.0),
            transport=transport,
        )

    async def groups_with_prefix(self, prefix: str) -> list[AuthentikGroup]:
        groups: list[AuthentikGroup] = []
        page = 1
        while True:
            response = await self.http.get(
                "/api/v3/core/groups/",
                params={
                    "name__startswith": prefix,
                    "include_users": "true",
                    "page": page,
                    "page_size": PAGE_SIZE,
                },
            )
            response.raise_for_status()
            body = response.json()
            for group in body["results"]:
                if not group["name"].startswith(prefix):
                    continue
                users = tuple(
                    AuthentikUser(
                        pk=user["pk"],
                        username=user["username"],
                        name=user.get("name") or None,
                        email=user.get("email") or None,
                        is_active=user.get("is_active", True),
                        attributes=user.get("attributes") or {},
                    )
                    for user in group.get("users_obj") or []
                )
                groups.append(
                    AuthentikGroup(
                        name=group["name"],
                        num_pk=group["num_pk"],
                        attributes=group.get("attributes") or {},
                        users=users,
                    )
                )
            if not body.get("pagination", {}).get("next"):
                return groups
            page += 1

    async def close(self) -> None:
        await self.http.aclose()
