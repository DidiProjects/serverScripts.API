from collections.abc import AsyncIterator

from app.integrations.service_relay import RelayFailed, RelayReply


class FakeServiceRelay:
    """The node's services: `up` holds the ports whose health answers; each relayed call is kept and
    answered with `chunks`, as a model streaming its reply."""

    def __init__(self) -> None:
        self.up: set[int] = set()
        self.health: list[tuple[int, str]] = []
        self.calls: list[dict] = []
        self.chunks: list[bytes] = [b"data: ola\n\n", b"data: [DONE]\n\n"]
        self.closed = 0
        self.fail = False

    async def healthy(self, port: int, path: str) -> bool:
        self.health.append((port, path))
        return port in self.up

    async def send(self, port, method, path, query, headers, body) -> RelayReply:
        if self.fail:
            raise RelayFailed("ConnectError")
        self.calls.append(
            {"port": port, "method": method, "path": path, "query": query, "headers": headers, "body": body}
        )

        async def stream() -> AsyncIterator[bytes]:
            for chunk in self.chunks:
                yield chunk

        async def close() -> None:
            self.closed += 1

        return RelayReply(200, [("content-type", "text/event-stream")], stream(), close)
