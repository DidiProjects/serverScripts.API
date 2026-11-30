"""POSTs a signed webhook to a service (services/webhooks.py). No redirects: the URL the admin and
the service gave is the only place the body goes."""

from typing import Protocol

import httpx


class Sender(Protocol):
    async def post(self, url: str, body: bytes, headers: dict[str, str]) -> int:
        """The answer's status; 0 when nothing answered."""
        ...


class HttpSender:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.http = httpx.AsyncClient(
            timeout=httpx.Timeout(10.0), follow_redirects=False, transport=transport
        )

    async def post(self, url: str, body: bytes, headers: dict[str, str]) -> int:
        try:
            return (await self.http.post(url, content=body, headers=headers)).status_code
        except httpx.HTTPError:
            return 0

    async def close(self) -> None:
        await self.http.aclose()
