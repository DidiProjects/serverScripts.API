import itertools
from typing import Any

from app.integrations.authentik.port import AuthentikError, AuthentikGroup, AuthentikUser


class FakeAuthentik:
    """Users and groups held in memory, as the tests set them; `fail` makes the next call refuse."""

    def __init__(self, users: list[AuthentikUser] | None = None) -> None:
        self.users = {user.username: user for user in users or []}
        self.groups: dict[str, AuthentikGroup] = {}
        self.members: dict[str, set[int]] = {}
        self.fail = False
        self._num = itertools.count(1)

    def _check(self) -> None:
        if self.fail:
            self.fail = False
            raise AuthentikError("authentik: refused")

    async def user(self, username: str) -> AuthentikUser | None:
        self._check()
        return self.users.get(username)

    async def create_group(self, name: str, attributes: dict[str, Any]) -> AuthentikGroup:
        self._check()
        if any(group.name == name for group in self.groups.values()):
            raise AuthentikError("authentik: POST answered 400")
        num = next(self._num)
        group = AuthentikGroup(name=name, num_pk=num, attributes=attributes, pk=f"g-{num}")
        self.groups[group.pk] = group
        self.members[group.pk] = set()
        return group

    async def delete_group(self, group_pk: str) -> None:
        self._check()
        self.groups.pop(group_pk, None)
        self.members.pop(group_pk, None)

    async def add_user(self, group_pk: str, user_pk: int) -> None:
        self._check()
        self.members[group_pk].add(user_pk)

    async def remove_user(self, group_pk: str, user_pk: int) -> None:
        self._check()
        self.members.get(group_pk, set()).discard(user_pk)

    async def group_users(self, group_pk: str) -> set[int] | None:
        self._check()
        return set(self.members[group_pk]) if group_pk in self.members else None

    def named(self, name: str) -> AuthentikGroup | None:
        return next((group for group in self.groups.values() if group.name == name), None)
