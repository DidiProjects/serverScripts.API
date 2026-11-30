from app.integrations.git_gateway.port import GitGatewayError


class FakeGitGateway:
    """Links per project; `unreachable` holds the repos the platform's app cannot reach."""

    def __init__(self) -> None:
        self.linked: dict[str, dict[str, str]] = {}
        self.unreachable: set[str] = set()
        self.down = False

    async def link(self, project: str, repo: str, mode: str) -> None:
        if self.down:
            raise GitGatewayError("unavailable")
        if repo in self.unreachable:
            raise GitGatewayError("unreachable")
        self.linked.setdefault(project, {})[repo] = mode

    async def unlink(self, project: str, repo: str) -> None:
        if self.down:
            raise GitGatewayError("unavailable")
        self.linked.get(project, {}).pop(repo, None)

    async def links(self, project: str) -> dict[str, str]:
        if self.down:
            raise GitGatewayError("unavailable")
        return dict(self.linked.get(project, {}))
