"""The admin's projects (roadmap 6.3): what each holds and when it expires, and the quota, the
high class until a date, the retention date and the internet access (plan decision 12.24). All
audited; a quota change reaches the storage-gateway first, so the database never promises space
the disk does not give."""

from datetime import UTC, datetime

from app.core.errors import InvalidRequest, NotFound, PlatformUnavailable
from app.core.logging import get_logger
from app.core.principal import Person
from app.domain.packages import invalid_names, normalized
from app.domain.schemas.admin import AdminMember, AdminProject, ProjectChange
from app.integrations.storage_gateway.port import GatewayRefused, StorageGateway
from app.repositories.packages import PackageListRepository
from app.repositories.people import PeopleRepository
from app.repositories.projects import ProjectRepository
from app.services.audit import Actor, AuditService

log = get_logger(__name__)


class AdminProjects:
    def __init__(
        self,
        projects: ProjectRepository,
        people: PeopleRepository,
        audit: AuditService,
        gateway: StorageGateway,
        packages: PackageListRepository,
    ) -> None:
        self.packages = packages
        self.projects = projects
        self.people = people
        self.audit = audit
        self.gateway = gateway

    async def list(self) -> list[AdminProject]:
        """Every active project with its members (who, never what they hold)."""
        return [
            _view(project, members, await self.projects.members(project.id))
            for project, members in await self.projects.all_active()
        ]

    async def change(
        self, admin: Person, slug: str, change: ProjectChange, now: datetime | None = None
    ) -> AdminProject:
        now = now or datetime.now(UTC)
        project = await self.projects.active_by_slug(slug)
        if project is None:
            raise NotFound()
        values = change.model_dump(exclude_unset=True)
        if not values:
            raise InvalidRequest("Nada para mudar.")
        if values.get("project_class") == "alta":
            until = values.get("class_until")
            if until is None or until.tzinfo is None or until <= now:
                raise InvalidRequest(
                    "A classe alta precisa de uma data futura de volta.", fields={"class_until": "required"}
                )
        elif values.get("project_class") == "normal":
            values["class_until"] = None
        elif "class_until" in values:
            raise InvalidRequest(
                "A data de volta só acompanha a classe alta.", fields={"class_until": "with_class"}
            )
        expires = values.get("expires_at")
        if expires is not None and (expires.tzinfo is None or expires <= now):
            raise InvalidRequest(
                "A retenção precisa ir para uma data futura.", fields={"expires_at": "future"}
            )

        quota = values.get("quota_bytes")
        if quota is not None and project.storage_ready_at is not None:
            try:
                usage = await self.gateway.platform("quota", project.slug, quota_bytes=quota)
            except GatewayRefused as error:
                log.warning("quota not changed", extra={"code": error.code})
                raise PlatformUnavailable(
                    "O armazenamento não aceitou a nova cota agora; tente de novo."
                ) from None
            values["used_bytes"] = int(usage.get("used", project.used_bytes))
        project_id, slug = project.id, project.slug
        await self.projects.update(project_id, **values)
        row = await self.people.by_username(admin.username)
        details = {
            k: (v.isoformat() if isinstance(v, datetime) else v)
            for k, v in values.items()
            if k != "used_bytes"
        }
        await self.audit.record(
            Actor("admin", row.id if row else None),
            "project.updated",
            project_id=project_id,
            target_kind="project",
            target_ref=slug,
            details=details,
        )
        await self.projects.db.commit()
        for found, members in await self.projects.all_active():
            if found.id == project_id:
                return _view(found, members, await self.projects.members(project_id))
        raise NotFound()

    async def replace_default_list(
        self, admin: Person, runtime: str, names: list[str]
    ) -> dict[str, list[str]]:
        """The list every project without its own starts with (roadmap 6.4). Audited by count:
        package names like data.table read as file names to the audit's guard."""
        packages = normalized(names)
        bad = invalid_names(runtime, packages)
        if bad:
            raise InvalidRequest("Nomes de pacote inválidos.", packages={runtime: bad})
        row = await self.people.by_username(admin.username)
        await self.packages.replace(None, runtime, packages, row.id if row else None)
        await self.audit.record(
            Actor("admin", row.id if row else None),
            "packages.defaults_changed",
            details={"runtime": runtime, "count": len(packages)},
        )
        await self.projects.db.commit()
        return await self.packages.lists(None)


def _view(project, members: int, people=()) -> AdminProject:
    return AdminProject(
        slug=project.slug,
        name=project.name,
        kind=project.kind,
        members=members,
        people=[AdminMember(username=p.username, display_name=p.display_name) for p in people],
        used_bytes=project.used_bytes,
        quota_bytes=project.quota_bytes,
        project_class=project.project_class,
        class_until=project.class_until,
        internet_access=project.internet_access,
        last_used_at=project.last_used_at,
        expires_at=project.expires_at,
        storage_ready=project.storage_ready_at is not None,
    )
