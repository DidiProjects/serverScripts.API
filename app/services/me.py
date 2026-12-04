from datetime import timedelta

from app.core.errors import PlatformUnavailable
from app.core.principal import Person
from app.domain.schemas.me import Limits, Me, ProjectSummary
from app.integrations.slurm.port import Slurm
from app.repositories.projects import ProjectRepository
from app.repositories.settings import SettingsRepository
from app.services.node import session_node


class MeService:
    def __init__(self, projects: ProjectRepository, settings: SettingsRepository, slurm: Slurm) -> None:
        self.projects = projects
        self.settings = settings
        self.slurm = slurm

    async def describe(self, person: Person) -> Me:
        limits = await self.settings.all()
        projects = await self.projects.active_with_member_counts(person.project_slugs)
        cpus = limits["session.cpus"]
        try:
            node = await session_node(self.slurm)
        except PlatformUnavailable:
            # Every page asks /v1/me: a silent queue leaves the memory unknown, not the page broken.
            node = None
        top = min(cpus["max"], node.cpus) if node else cpus["max"]
        return Me(
            username=person.username,
            display_name=person.display_name,
            is_admin=person.is_admin,
            projects=[ProjectSummary(slug=p.slug, name=p.name, kind=p.kind, members=n) for p, n in projects],
            limits=Limits(
                cpus=(cpus["min"], top),
                cpus_default=min(cpus["default"], top),
                memory_mb_per_cpu=node.memory_mb_per_cpu if node else None,
                hours=(limits["session.hours"]["min"], limits["session.hours"]["max"]),
                duration=(
                    timedelta(hours=limits["session.hours"]["min"]),
                    timedelta(hours=limits["session.hours"]["max"]),
                ),
                duration_default=timedelta(hours=limits["session.hours"]["default"]),
                concurrent_sessions=limits["session.max_concurrent_per_person"],
                weekly_scheduled_hours=limits["schedule.weekly_hours_per_person"],
                projects=limits["project.max_per_person"],
            ),
        )
