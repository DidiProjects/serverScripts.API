from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class Entry:
    name: str
    type: str  # "file", "dir" or "other"
    size: int | None
    mtime: int
    uid: int


class GatewayRefused(Exception):
    """The storage-gateway answered with an error code (docs/INTEGRACOES.md, section 3)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class StorageGateway(Protocol):
    """The platform's storage-gateway: every call names the project and the person it acts as.
    There is no read."""

    async def call(
        self, op: str, project: str, person: str, key: str | None = None, **fields: Any
    ) -> dict[str, Any]: ...

    async def append(
        self, project: str, person: str, upload_id: str, offset: int, data: bytes, key: str | None = None
    ) -> int: ...

    async def platform(self, op: str, project: str, key: str | None = None, **fields: Any) -> dict[str, Any]:
        """The operations the gateway runs as root, for no person: create (the encrypted folder
        under its quota) and quota (used bytes and limit, optionally a new limit)."""
        ...
