from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class AuthentikUser:
    pk: int
    username: str
    name: str | None = None
    email: str | None = None
    is_active: bool = True
    attributes: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AuthentikGroup:
    name: str
    num_pk: int
    attributes: dict[str, Any] = field(default_factory=dict)
    users: tuple[AuthentikUser, ...] = ()


class Authentik(Protocol):
    async def groups_with_prefix(self, prefix: str) -> list[AuthentikGroup]:
        """Every group whose name starts with `prefix`, with its members."""
        ...
