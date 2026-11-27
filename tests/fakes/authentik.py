from app.integrations.authentik.port import AuthentikGroup


class FakeAuthentik:
    """Groups held in memory, as the tests set them."""

    def __init__(self, groups: list[AuthentikGroup] | None = None) -> None:
        self.groups = list(groups or [])

    async def groups_with_prefix(self, prefix: str) -> list[AuthentikGroup]:
        return [group for group in self.groups if group.name.startswith(prefix)]
