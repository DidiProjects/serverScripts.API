from typing import Literal, Protocol

Mode = Literal["read", "read_write"]


class GitGatewayError(Exception):
    """The git-gateway refused or failed; `code` is its answer (unreachable, not_found, ...)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class GitGateway(Protocol):
    async def link(self, project: str, repo: str, mode: Mode) -> None:
        """`repo` is <owner>/<name>; GitGatewayError("unreachable") when the platform's GitHub App
        cannot reach it."""
        ...

    async def unlink(self, project: str, repo: str) -> None:
        """A link already gone is not an error."""
        ...

    async def links(self, project: str) -> dict[str, str]: ...
