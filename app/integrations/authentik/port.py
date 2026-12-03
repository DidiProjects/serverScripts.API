from dataclasses import dataclass, field
from typing import Any, Protocol


class AuthentikError(Exception):
    """authentik did not answer, or refused a change."""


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
    pk: str = ""


class Authentik(Protocol):
    """People live in authentik; of groups, the API writes only the mirror groups exec-proj-<slug>
    of the projects it holds (services/projects.py)."""

    async def user(self, username: str) -> AuthentikUser | None:
        """The active or inactive user named `username`, or None."""
        ...

    async def create_group(self, name: str, attributes: dict[str, Any]) -> AuthentikGroup: ...

    async def delete_group(self, group_pk: str) -> None:
        """Gone already counts as done."""
        ...

    async def add_user(self, group_pk: str, user_pk: int) -> None: ...

    async def remove_user(self, group_pk: str, user_pk: int) -> None: ...

    async def group_users(self, group_pk: str) -> set[int] | None:
        """The pks of the group's users; None if the group is gone."""
        ...
