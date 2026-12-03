from datetime import timedelta

from app.core.principal import Person
from app.domain.schemas.me import Limits, Me, ProjectSummary
from app.repositories.projects import ProjectRepository
from app.repositories.settings import SettingsRepository


class MeService:
    def __init__(
        self, projects: ProjectRepository, settings: SettingsRepository, memory_mb_per_cpu: int
    ) -> None:
        self.projects = projects
        self.settings = settings
        self.memory_mb_per_cpu = memory_mb_per_cpu

    async def describe(self, person: Person) -> Me:
        limits = await self.settings.all()
        projects = await self.projects.active_with_member_counts(person.project_slugs)
        return Me(
            username=person.username,
            display_name=person.display_name,
            is_admin=person.is_admin,
            projects=[ProjectSummary(slug=p.slug, name=p.name, kind=p.kind, members=n) for p, n in projects],
            limits=Limits(
                cpus=(limits["session.cpus"]["min"], limits["session.cpus"]["max"]),
                cpus_default=limits["session.cpus"]["default"],
                memory_mb_per_cpu=self.memory_mb_per_cpu,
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
