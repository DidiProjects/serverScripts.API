"""reconcile_projects: the mirror of each project outside the database, put back as the database
says (decided 2026-12-03: projects and their members live here, services/projects.py). Each run,
for every active project the API made:
- the authentik group exec-proj-<slug> has exactly the members' users (the node's sssd reads it:
  the project folder's group, the person's groups in a Slurm job);
- the Slurm account proj-<slug>, under root so it inherits the classes, has exactly the members
  associated: sessions are submitted with it, and Slurm refuses one it does not know.
A failure on one project is logged and the next run tries again; the database is never changed
here.
"""

from dataclasses import dataclass
from typing import Any

from app.core.logging import get_logger
from app.integrations.authentik.port import Authentik, AuthentikError, AuthentikGroup, AuthentikUser
from app.integrations.slurm.port import Slurm, SlurmError
from app.repositories.projects import ProjectRepository

log = get_logger(__name__)


@dataclass(frozen=True)
class IdNumbering:
    """authentik's LDAP provider: uidNumber = uidStartNumber + user pk and gidNumber = gidStartNumber
    + group num_pk, unless the object carries its own uidNumber / gidNumber attribute. The starts
    must equal the provider's (docs/INTEGRACOES.md, section 4)."""

    uid_start: int
    gid_start: int

    @staticmethod
    def _attribute(attributes: dict[str, Any], name: str) -> int | None:
        value = attributes.get(name)
        try:
            return int(value) if value is not None else None
        except TypeError, ValueError:
            return None

    def uid(self, user: AuthentikUser) -> int:
        return self._attribute(user.attributes, "uidNumber") or self.uid_start + user.pk

    def person_gid(self, user: AuthentikUser) -> int:
        # The person's own group: the provider gives each user a group with their uid number.
        return self._attribute(user.attributes, "gidNumber") or self.uid(user)

    def group_gid(self, group: AuthentikGroup) -> int:
        return self._attribute(group.attributes, "gidNumber") or self.gid_start + group.num_pk


@dataclass
class ReconcileResult:
    projects: int = 0
    added: int = 0
    removed: int = 0
    failures: int = 0


class ProjectReconcile:
    def __init__(self, authentik: Authentik, projects: ProjectRepository, slurm: Slurm) -> None:
        self.authentik = authentik
        self.projects = projects
        self.slurm = slurm

    async def run(self) -> ReconcileResult:
        result = ReconcileResult()
        for project in await self.projects.with_group():
            slug, group_pk = project.slug, project.authentik_group
            members = await self.projects.members(project.id)
            wanted = {m.authentik_pk for m in members if m.authentik_pk is not None}
            result.projects += 1
            try:
                current = await self.authentik.group_users(group_pk)
                if current is None:
                    log.error("mirror group missing", extra={"project": slug})
                    result.failures += 1
                else:
                    for pk in wanted - current:
                        await self.authentik.add_user(group_pk, pk)
                        result.added += 1
                    for pk in current - wanted:
                        await self.authentik.remove_user(group_pk, pk)
                        result.removed += 1
                await self.slurm.ensure_account(f"proj-{slug}", slug)
                await self.slurm.set_account_users(f"proj-{slug}", {m.username for m in members})
            except (AuthentikError, SlurmError) as error:
                log.warning(
                    "project mirror not reconciled",
                    extra={"project": slug, "error_type": type(error).__name__},
                )
                result.failures += 1
        log.info("projects reconciled", extra=result.__dict__)
        return result
