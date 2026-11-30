"""Repositories linked to a project (roadmap 7.4). Any member links or unlinks one; the
git-gateway checks the platform's GitHub App reaches it and only then is it stored. project_repos
is the source: the worker's sync_repos reapplies to the gateway any link it lacks. Only GitHub.
Audited by the link's id and mode, since a repository's name can read as a file name."""

import re
import uuid

from app.core.errors import InvalidRequest, NotFound, PlatformUnavailable, RepoUnreachable
from app.core.logging import get_logger
from app.infrastructure.database.models import ProjectRow
from app.integrations.git_gateway.port import GitGateway, GitGatewayError
from app.repositories.repos import RepoRepository, RepoTaken
from app.services.audit import Actor, AuditService
from app.services.files import AlreadyExists

log = get_logger(__name__)
GITHUB = re.compile(r"^https://github\.com/([A-Za-z0-9-]{1,39})/([A-Za-z0-9._-]{1,100}?)(?:\.git)?/?$")


def repo_of(url: str) -> str:
    """<owner>/<name> of a GitHub URL, or InvalidRequest."""
    found = GITHUB.match(url)
    if not found or found.group(2) in (".", ".."):
        raise InvalidRequest(
            "Só repositórios do GitHub: https://github.com/<dono>/<repositório>.", fields={"url": "github"}
        )
    return f"{found.group(1)}/{found.group(2)}"


class Repos:
    def __init__(self, repos: RepoRepository, gateway: GitGateway, audit: AuditService) -> None:
        self.repos = repos
        self.gateway = gateway
        self.audit = audit

    async def list(self, project: ProjectRow) -> list[dict]:
        return await self.repos.of(project.id)

    async def link(self, project: ProjectRow, actor: Actor, url: str, mode: str) -> dict:
        repo = repo_of(url)
        canonical = f"https://github.com/{repo}"
        project_id, slug = project.id, project.slug
        try:
            await self.gateway.link(slug, repo, mode)
        except GitGatewayError as error:
            if error.code == "unreachable":
                raise RepoUnreachable(
                    "A plataforma não alcança esse repositório: instale o app da plataforma nele no GitHub."
                ) from None
            log.error("repository not linked", extra={"code": error.code})
            raise PlatformUnavailable("O serviço de repositórios não respondeu; tente de novo.") from None
        try:
            repo_id = await self.repos.add(project_id, canonical, mode, actor.id)
        except RepoTaken:
            raise AlreadyExists("Esse repositório já está vinculado ao projeto.") from None
        await self.audit.record(
            actor,
            "project.repo_linked",
            project_id=project_id,
            target_kind="repo",
            target_ref=str(repo_id),
            details={"mode": mode},
        )
        await self.repos.db.commit()
        return next(r for r in await self.repos.of(project_id) if r["id"] == repo_id)

    async def unlink(self, project: ProjectRow, actor: Actor, repo_id: uuid.UUID) -> None:
        project_id, slug = project.id, project.slug
        found = await self.repos.get(project_id, repo_id)
        if found is None:
            raise NotFound()
        try:
            await self.gateway.unlink(slug, repo_of(found["url"]))
        except GitGatewayError as error:
            log.error("repository not unlinked", extra={"code": error.code})
            raise PlatformUnavailable("O serviço de repositórios não respondeu; tente de novo.") from None
        await self.repos.remove(repo_id)
        await self.audit.record(
            actor, "project.repo_unlinked", project_id=project_id, target_kind="repo", target_ref=str(repo_id)
        )
        await self.repos.db.commit()


async def sync_repos(repos: RepoRepository, gateway: GitGateway) -> int:
    """Reapplies to the git-gateway the links of project_repos it lacks (or holds in another mode)."""
    by_project: dict[str, dict[str, str]] = {}
    for slug, url, mode in await repos.all_active():
        by_project.setdefault(slug, {})[repo_of(url)] = mode
    applied = 0
    for slug, wanted in by_project.items():
        try:
            present = await gateway.links(slug)
            for repo, mode in wanted.items():
                if present.get(repo) != mode:
                    await gateway.link(slug, repo, mode)
                    applied += 1
        except GitGatewayError as error:
            log.warning("links not reapplied", extra={"project": slug, "code": error.code})
    return applied
