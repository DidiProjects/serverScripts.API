"""idle_check (roadmap 5.2): counts the idle minutes of every ready session (domain/idle.py), warns
at idle.warn_minutes and ends it at idle.end_minutes.

The warning reaches the IDE through the job (plan decision 12.23): the job's comment becomes
exec-idle:<epoch of the end>, which the session reads; an active minute clears it.
"""

from datetime import UTC, datetime, timedelta

from app.core.logging import get_logger
from app.domain.idle import Rules, Sample, idle_minute, step
from app.domain.session_state import EndReason, Event
from app.infrastructure.database.models import PersonRow, ProjectRow, SessionRow
from app.integrations.job_activity import JobActivity
from app.integrations.jupyterhub.port import HubError
from app.integrations.slurm.port import SlurmError
from app.services.audit import Actor
from app.services.sessions import SHOWN_ZONE, SessionService

log = get_logger(__name__)


class IdleCheck:
    def __init__(self, sessions: SessionService, activity: JobActivity) -> None:
        self.sessions = sessions
        self.activity = activity

    async def run(self, now: datetime | None = None) -> int:
        """Checks every ready session; returns how many it ended."""
        now = now or datetime.now(UTC)
        limits = await self.sessions.settings.all()
        rules = Rules(limits["idle.warn_minutes"], limits["idle.end_minutes"], limits["idle.cpu_threshold"])
        db = self.sessions.sessions.db
        ended = 0
        for session, project, owner in await self.sessions.sessions.ready():
            try:
                ended += await self.check(session, project, owner, rules, now)
                await db.commit()
            except Exception as error:
                await db.rollback()
                log.error(
                    "idle check failed",
                    extra={"session": str(session.id), "error_type": type(error).__name__},
                )
        return ended

    async def check(
        self, session: SessionRow, project: ProjectRow, owner: PersonRow, rules: Rules, now: datetime
    ) -> bool:
        service = self.sessions
        status = await service.hub.server(owner.username, project.slug)
        current = self.activity.read(session.slurm_job_id) if session.slurm_job_id else None
        previous = Sample(session.cpu_seconds, session.cpu_sampled_at) if session.cpu_sampled_at else None
        idle = idle_minute(
            status.last_activity if status else None, now, previous, current, rules.cpu_threshold
        )
        result = step(session.idle_minutes, session.idle_warned_at is not None, idle, rules)
        values: dict = {"idle_minutes": result.minutes}
        if current is not None:
            values |= {"cpu_seconds": current.cpu_seconds, "cpu_sampled_at": current.at}

        if result.action == "warn":
            end_at = (now + timedelta(minutes=rules.end_minutes - result.minutes)).replace(microsecond=0)
            await self._comment(session, f"exec-idle:{int(end_at.timestamp())}")
            await service.notifier.event(
                {"person": owner.username},
                "session.idle_warning",
                {"session_id": str(session.id), "project": project.slug, "end_at": end_at.isoformat()},
            )
            local = end_at.astimezone(SHOWN_ZONE).strftime("%H:%M")
            await service.notifier.email(
                owner.email,
                f"Sua sessão em {project.name} está parada",
                f"Sua sessão no projeto {project.name} está sem uso há {result.minutes} minutos e será "
                f"encerrada às {local}.\nPara mantê-la, volte ao IDE.",
            )
            values["idle_warned_at"] = now
        elif result.action == "clear":
            await self._comment(session, "")
            values["idle_warned_at"] = None
        await service.sessions.set(session.id, **values)
        for key, value in values.items():
            setattr(session, key, value)

        if result.action != "end":
            return False
        try:
            await service.hub.stop(owner.username, project.slug)
        except HubError as error:
            log.error("idle session not stopped", extra={"error_type": type(error).__name__})
            return False
        await service._apply(session, Event.END, EndReason.IDLE, now=now)
        await service.audit.record(
            Actor("platform"),
            "session.ended_idle",
            project_id=project.id,
            target_kind="session",
            target_ref=str(session.id),
            details={"idle_minutes": result.minutes},
        )
        return True

    async def _comment(self, session: SessionRow, comment: str) -> None:
        """Best effort: the e-mail and the event still go if Slurm refuses."""
        if not session.slurm_job_id:
            return
        try:
            await self.sessions.slurm.set_comment(session.slurm_job_id, comment)
        except SlurmError as error:
            log.warning("job comment not set", extra={"error_type": type(error).__name__})
