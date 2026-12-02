from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol


@dataclass(frozen=True)
class ServerStatus:
    """A named server (one per project) as the hub reports it."""

    ready: bool
    pending: str | None  # "spawn", "stop" or None
    url: str | None  # the hub's path to it, e.g. /user/ana/painel/
    last_activity: datetime | None
    job_id: int | None  # batchspawner's Slurm job, from the server's state


class HubError(Exception):
    """The hub refused or failed a request."""


class Hub(Protocol):
    async def start(self, user: str, server: str, options: dict[str, Any]) -> None: ...

    async def server(self, user: str, server: str) -> ServerStatus | None: ...

    async def stop(self, user: str, server: str) -> None: ...
