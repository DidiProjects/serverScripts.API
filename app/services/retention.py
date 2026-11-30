"""Retention (roadmap 7.3): a project unused for retention.days closes by itself. Its members get
the retention_warning e-mail retention.warn_days before (once per expiry date), and on the date
it closes as a member would close it (services/project_close.py), with reason retention. A
project with a session open, waiting or booked is not closed: the session's use moves the date."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import update

from app.core.errors import ProjectInUse
from app.core.logging import get_logger
from app.infrastructure.database.models import ProjectRow
from app.repositories.projects import ProjectRepository
from app.repositories.settings import SettingsRepository
from app.services.audit import Actor
from app.services.project_close import ProjectClosing
from app.services.sessions import SHOWN_ZONE

log = get_logger(__name__)


class Retention:
    def __init__(
        self, projects: ProjectRepository, settings: SettingsRepository, closing: ProjectClosing
    ) -> None:
        self.projects = projects
        self.settings = settings
        self.closing = closing
        self.db = projects.db

    async def run(self, now: datetime | None = None) -> dict[str, int]:
        now = now or datetime.now(UTC)
        warn_days = (await self.settings.all())["retention.warn_days"]
        warned = closed = 0
        for project in await self.projects.expiring(now + timedelta(days=warn_days)):
            project_id, slug, name, expires = project.id, project.slug, project.name, project.expires_at
            try:
                if expires <= now:
                    await self.closing.start(project, Actor("platform"), "retention", now)
                    closed += await self.closing.finish(project_id, now)
                elif project.retention_warned_at is None:
                    await self._warn(project_id, name, expires, now)
                    warned += 1
            except ProjectInUse:
                await self.db.rollback()
                log.info("expired project kept: a session holds it", extra={"project": slug})
            except Exception as error:
                await self.db.rollback()
                log.error("retention failed", extra={"project": slug, "error_type": type(error).__name__})
        return {"warned": warned, "closed": closed}

    async def _warn(self, project_id, name: str, expires: datetime, now: datetime) -> None:
        days = max(1, (expires - now).days)
        when = expires.astimezone(SHOWN_ZONE).strftime("%d/%m às %H:%M")
        for member in await self.projects.members(project_id):
            await self.closing.notifier.email(
                member.email, "retention_warning", project=name, days=days, date_time=when
            )
        await self.db.execute(
            update(ProjectRow).where(ProjectRow.id == project_id).values(retention_warned_at=now)
        )
        await self.db.commit()
