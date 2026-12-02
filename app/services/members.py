"""sync_members (roadmap 1.2): the projects, their people and memberships, from authentik.

A project is the authentik group exec-proj-<slug> (plan, section 4): the platform never creates or
manages groups, it follows them. Each run:
- creates the projects of new groups (name and kind from the group's attributes "name" and
  "kind", else the slug and the member count) and keeps their gid as the LDAP provider gives it;
- creates or updates the people in them, uid and gid as the LDAP provider computes them, so they
  match what sssd shows on the node;
- replaces each project's member list with the group's;
- keeps the project's Slurm account (proj-<slug>, under root, so it inherits the classes) with
  exactly its active members associated: sessions are submitted with that account, and Slurm
  refuses one it does not know ("Invalid account", the VM's first session, 2026-12-02).
A group that disappears leaves its project alone: closing a project is a decision (12.16), never a
side effect of a sync. Tokens decide access anyway; these rows serve e-mails, audit and the admin.
"""

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from app.core.logging import get_logger
from app.core.principal import PROJECT_GROUP_PREFIX
from app.integrations.authentik.port import Authentik, AuthentikGroup, AuthentikUser
from app.integrations.slurm.port import Slurm, SlurmError
from app.repositories.people import PeopleRepository
from app.repositories.projects import ProjectRepository
from app.repositories.settings import SettingsRepository

log = get_logger(__name__)
_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")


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
class SyncResult:
    projects_created: int = 0
    projects_seen: int = 0
    people: int = 0
    skipped_groups: int = 0
    slurm_failures: int = 0


class MemberSync:
    def __init__(
        self,
        authentik: Authentik,
        projects: ProjectRepository,
        people: PeopleRepository,
        settings: SettingsRepository,
        numbering: IdNumbering,
        slurm: Slurm,
    ) -> None:
        self.authentik = authentik
        self.slurm = slurm
        self.projects = projects
        self.people = people
        self.settings = settings
        self.numbering = numbering

    async def run(self, now: datetime | None = None) -> SyncResult:
        now = now or datetime.now(UTC)
        settings = await self.settings.all()
        retention = timedelta(days=settings["retention.days"])
        quota = settings["project.default_quota_bytes"]
        result = SyncResult()
        seen_people: set[str] = set()
        for group in await self.authentik.groups_with_prefix(PROJECT_GROUP_PREFIX):
            slug = group.name.removeprefix(PROJECT_GROUP_PREFIX)
            if not _SLUG.match(slug):
                log.warning("group skipped: not a valid project slug", extra={"group_pk": group.num_pk})
                result.skipped_groups += 1
                continue
            active = [user for user in group.users if user.is_active]
            kind = group.attributes.get("kind")
            if kind not in ("individual", "team"):
                kind = "individual" if len(active) == 1 else "team"
            name = group.attributes.get("name") if isinstance(group.attributes.get("name"), str) else slug
            project_id, created = await self.projects.ensure(
                slug=slug,
                name=name,
                kind=kind,
                gid=self.numbering.group_gid(group),
                quota_bytes=quota,
                expires_at=now + retention,
            )
            result.projects_seen += 1
            result.projects_created += created
            person_ids = []
            for user in active:
                person_ids.append(
                    await self.people.upsert(
                        username=user.username,
                        display_name=user.name,
                        email=user.email,
                        uid=self.numbering.uid(user),
                        gid=self.numbering.person_gid(user),
                    )
                )
                seen_people.add(user.username)
            await self.projects.replace_members(project_id, person_ids, now)
            account = f"proj-{slug}"
            try:
                await self.slurm.ensure_account(account, slug)
                await self.slurm.set_account_users(account, {user.username for user in active})
            except SlurmError as error:
                # The next run tries again; the database side of the sync stands.
                log.warning("slurm account not synced", extra={"project": slug, "error": str(error)})
                result.slurm_failures += 1
        result.people = len(seen_people)
        log.info(
            "members synced",
            extra={
                "projects": result.projects_seen,
                "projects_created": result.projects_created,
                "people": result.people,
                "skipped_groups": result.skipped_groups,
                "slurm_failures": result.slurm_failures,
            },
        )
        return result
