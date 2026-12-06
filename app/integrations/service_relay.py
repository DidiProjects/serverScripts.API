"""The way into a service session (INFRA plan 5.10): HTTP to the node, on the port the API chose
for that session. The host is fixed by configuration and the port comes from the database, so
nothing in a client's request can pick where it goes; the node's firewall lets only this API in."""

from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

import httpx

# Never passed on, either way: they describe one hop, not the message (RFC 9110, 7.6.1), or they
# carry the caller's credentials, which are the API's business and never the service's.
HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
    "host",
    "content-length",
    "authorization",
    "cookie",
    "set-cookie",
}


def passable(headers: list[tuple[str, str]]) -> list[tuple[str, str]]:
    return [(k, v) for k, v in headers if k.lower() not in HOP and not k.lower().startswith("x-forwarded-")]


@dataclass
class RelayReply:
    status: int
    headers: list[tuple[str, str]]
    body: AsyncIterator[bytes]
    close: Callable[[], Awaitable[None]]


class RelayFailed(Exception):
    """The service did not answer (not listening, or gone mid-reply)."""


class ServiceRelay(Protocol):
    async def healthy(self, port: int, path: str) -> bool: ...

    async def send(
        self,
        port: int,
        method: str,
        path: str,
        query: str,
        headers: list[tuple[str, str]],
        body: bytes,
    ) -> RelayReply: ...


class HttpServiceRelay:
    def __init__(self, host: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.host = host
        # A model may think for minutes between two tokens; a service that stops answering is
        # still cut by the read timeout.
        self.http = httpx.AsyncClient(
            timeout=httpx.Timeout(connect=5.0, read=300.0, write=60.0, pool=5.0),
            follow_redirects=False,
            transport=transport,
        )

    def _url(self, port: int, path: str, query: str = "") -> httpx.URL:
        return httpx.URL(scheme="http", host=self.host, port=port, path=path, query=query.encode())

    async def healthy(self, port: int, path: str) -> bool:
        try:
            reply = await self.http.get(self._url(port, path), timeout=5.0)
        except httpx.HTTPError:
            return False
        return reply.status_code == 200

    async def send(
        self,
        port: int,
        method: str,
        path: str,
        query: str,
        headers: list[tuple[str, str]],
        body: bytes,
    ) -> RelayReply:
        request = self.http.build_request(
            method, self._url(port, path, query), headers=passable(headers), content=body
        )
        try:
            reply = await self.http.send(request, stream=True)
        except httpx.HTTPError as error:
            raise RelayFailed(type(error).__name__) from None
        return RelayReply(
            reply.status_code, passable(list(reply.headers.items())), reply.aiter_raw(), reply.aclose
        )
