"""Sessions "as soon as possible" (roadmap 3.3): ask, follow and end.

Asking checks the limits, takes the project's lock (the database's exclusion constraint decides,
not this code) and starts the project's named server in the hub, which submits the job as the
person. Following reads the hub and Slurm and moves the session through domain/session_state.py;
until the worker reconciles in the background (3.4), reading a session refreshes it.
"""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.core.errors import (
    AppError,
    Forbidden,
    InvalidRequest,
    LimitExceeded,
    NotFound,
    ProjectLocked,
    TooManySessions,
)
from app.core.logging import get_logger
from app.core.principal import Person
from app.domain.schemas.sessions import ProjectRef, Queue, Session, SessionRequest
from app.domain.session_state import TERMINAL, EndReason, Event, InvalidTransition, State, next_state
from app.infrastructure.database.models import PersonRow, ProjectRow, SessionRow
from app.integrations.jupyterhub.port import Hub, HubError
from app.integrations.slurm.port import Slurm
from app.repositories.people import PeopleRepository
from app.repositories.sessions import LockTaken, SessionRepository
from app.repositories.settings import SettingsRepository
from app.services.audit import Actor, AuditService

log = get_logger(__name__)

# Slurm states after which the job is gone, and the ones that mean it failed.
_FINISHED = {
    "COMPLETED",
    "CANCELLED",
    "TIMEOUT",
    "PREEMPTED",
    "DEADLINE",
    "OUT_OF_MEMORY",
    "FAILED",
    "NODE_FAIL",
    "BOOT_FAIL",
}
_FAILED = {"FAILED", "NODE_FAIL", "BOOT_FAIL", "OUT_OF_MEMORY"}


class PlatformUnavailable(AppError):
    code, status, title = "platform_unavailable", 503, "Plataforma indisponível"


class SessionService:
    def __init__(
        self,
        sessions: SessionRepository,
        people: PeopleRepository,
        settings: SettingsRepository,
        audit: AuditService,
        hub: Hub,
        slurm: Slurm,
        memory_mb_per_cpu: int,
        hub_public_url: str,
    ) -> None:
        self.sessions = sessions
        self.people = people
        self.settings = settings
        self.audit = audit
        self.hub = hub
        self.slurm = slurm
        self.memory_mb_per_cpu = memory_mb_per_cpu
        self.hub_public_url = hub_public_url.rstrip("/")

    # --- asking ---------------------------------------------------------------------------------

    async def request(
        self, person: Person, project: ProjectRow, request: SessionRequest, now: datetime | None = None
    ):
        now = now or datetime.now(UTC)
        if request.mode != "asap":
            raise InvalidRequest("Sessões com horário marcado chegam numa próxima versão.")
        limits = await self.settings.all()
        cpus, hours = limits["session.cpus"], limits["session.hours"]
        if (
            not cpus["min"] <= request.cpus <= cpus["max"]
            or not hours["min"] <= request.hours <= hours["max"]
        ):
            raise LimitExceeded(cpus=[cpus["min"], cpus["max"]], hours=[hours["min"], hours["max"]])
        row = await self.people.by_username(person.username)
        if row is None:
            raise Forbidden("Sua conta ainda está sendo preparada; tente de novo em alguns minutos.")
        if await self.sessions.live_count_for(row.id) >= limits["session.max_concurrent_per_person"]:
            raise TooManySessions(limit=limits["session.max_concurrent_per_person"])

        end = now + timedelta(hours=request.hours)
        values = {
            "project_id": project.id,
            "person_id": row.id,
            "ide": request.ide,
            "cpus": request.cpus,
            "memory_mb": request.cpus * self.memory_mb_per_cpu,
            "hours": Decimal(str(request.hours)),
            "mode": "asap",
            "internet": project.internet_access,
            "state": State.QUEUED.value,
            "hub_server": project.slug,
            "packages": request.packages or {},
        }
        try:
            session = await self.sessions.create(values, now, end)
        except LockTaken:
            # The rollback expired the loaded rows: only plain values from here.
            holder = await self.sessions.holder(values["project_id"], now, end)
            extra = {}
            if holder:
                held, by = holder
                extra = {"locked_by": by.display_name or by.username, "until": held.period.upper.isoformat()}
            raise ProjectLocked("Outra sessão está aberta ou marcada neste projeto.", **extra) from None
        await self.audit.record(
            Actor("person", row.id),
            "session.requested",
            project_id=project.id,
            target_kind="session",
            target_ref=str(session.id),
            details={"ide": request.ide, "cpus": request.cpus, "hours": request.hours},
        )
        await self.sessions.db.commit()

        options = {
            "ide": request.ide,
            "cpus": request.cpus,
            "hours": request.hours,
            "qos": _qos(project, now),
            "account": f"proj-{project.slug}",
            "internet": bool(project.internet_access),
        }
        try:
            await self.hub.start(person.username, project.slug, options)
        except HubError as error:
            log.error("hub refused a session", extra={"error_type": type(error).__name__})
            await self._apply(session, Event.FAILED, now=now)
            await self.sessions.db.commit()
            raise PlatformUnavailable(
                "O servidor de IDEs não aceitou a sessão agora; tente de novo."
            ) from None
        return session

    # --- following -------------------------------------------------------------------------------

    async def refresh(
        self, session: SessionRow, project: ProjectRow, owner: PersonRow, now: datetime | None = None
    ):
        """Moves the session by what the hub and Slurm say now."""
        now = now or datetime.now(UTC)
        if State(session.state) in TERMINAL:
            return
        status = await self.hub.server(owner.username, project.slug)
        if status and status.job_id and session.slurm_job_id is None:
            await self.sessions.set(session.id, slurm_job_id=status.job_id)
            session.slurm_job_id = status.job_id
        job = await self.slurm.get_job(session.slurm_job_id, owner.username) if session.slurm_job_id else None
        state = State(session.state)

        if job is not None and job.state in _FINISHED:
            if state is not State.ENDING and job.state in _FAILED:
                await self._apply(session, Event.FAILED, now=now)
            else:
                reason = EndReason(session.end_reason) if session.end_reason else None
                await self._apply(session, Event.JOB_GONE, reason, now=now)
            return
        if state is State.ENDING:
            if status is None and (job is None or job.state in _FINISHED):
                await self._apply(session, Event.JOB_GONE, EndReason(session.end_reason), now=now)
            return
        if job is not None and job.state == "PENDING" and job.start_time != session.expected_start:
            await self.sessions.set(session.id, expected_start=job.start_time)
            session.expected_start = job.start_time
        if state is State.QUEUED and job is not None and job.state == "RUNNING":
            started = job.start_time or now
            await self._apply(
                session,
                Event.ALLOCATED,
                now=now,
                started_at=started,
                ends_at=started + timedelta(hours=float(session.hours)),
            )
            state = State.STARTING
        if state is State.STARTING and status is not None and status.ready:
            await self._apply(session, Event.HUB_READY, now=now)

    async def end(
        self,
        person: Person,
        session: SessionRow,
        project: ProjectRow,
        owner: PersonRow,
        now: datetime | None = None,
    ) -> None:
        now = now or datetime.now(UTC)
        if owner.username != person.username:
            raise Forbidden("Só quem abriu a sessão a encerra.")
        state = State(session.state)
        if state in TERMINAL:
            return
        try:
            await self.hub.stop(owner.username, project.slug)
        except HubError as error:
            log.error("hub refused to stop a session", extra={"error_type": type(error).__name__})
            raise PlatformUnavailable("Não foi possível encerrar agora; tente de novo.") from None
        if state in (State.QUEUED, State.PREPARING, State.SCHEDULED):
            await self._apply(session, Event.CANCEL, now=now)
        else:
            await self._apply(session, Event.END, EndReason.USER, now=now)
        await self.audit.record(
            Actor("person", owner.id),
            "session.end_requested",
            project_id=project.id,
            target_kind="session",
            target_ref=str(session.id),
        )

    async def _apply(
        self, session: SessionRow, event: Event, reason: EndReason | None = None, *, now: datetime, **values
    ) -> None:
        try:
            transition = next_state(State(session.state), event, reason)
        except InvalidTransition:
            log.warning("transition ignored", extra={"state": session.state, "event": event.value})
            return
        values["state"] = transition.state.value
        if transition.end_reason:
            values["end_reason"] = transition.end_reason.value
        if transition.state is State.ENDED:
            values["ended_at"] = now
        await self.sessions.set(session.id, **values)
        for key, value in values.items():
            setattr(session, key, value)

    # --- reading ---------------------------------------------------------------------------------

    def view(
        self, session: SessionRow, project: ProjectRow, owner: PersonRow, hub_url: str | None
    ) -> Session:
        state = State(session.state)
        return Session(
            id=session.id,
            project=ProjectRef(slug=project.slug, name=project.name),
            owner=owner.username,
            ide=session.ide,
            cpus=session.cpus,
            memory_mb=session.memory_mb,
            hours=float(session.hours),
            internet=session.internet,
            mode=session.mode,
            state=state.value,
            end_reason=session.end_reason,
            queue=Queue(expected_start=session.expected_start) if state is State.QUEUED else None,
            starts_at=session.started_at,
            ends_at=session.ends_at,
            open_url=f"{self.hub_public_url}/{hub_url.lstrip('/')}"
            if state is State.READY and hub_url
            else None,
        )

    async def get_visible(self, person: Person, session_id: uuid.UUID):
        found = await self.sessions.get(session_id)
        if found is None or not person.is_member(found[1].slug):
            raise NotFound()
        return found


def _qos(project: ProjectRow, now: datetime) -> str:
    if project.project_class == "alta" and (project.class_until is None or project.class_until > now):
        return "alta"
    return "normal"


def build_session_service(db, hub: Hub, slurm: Slurm) -> SessionService:
    from app.core.config import get_settings

    settings = get_settings()
    return SessionService(
        SessionRepository(db),
        PeopleRepository(db),
        SettingsRepository(db),
        AuditService(db),
        hub,
        slurm,
        settings.SESSION_MEMORY_MB_PER_CPU,
        settings.JUPYTERHUB_PUBLIC_URL,
    )


async def reconcile(service: SessionService) -> int:
    """Refreshes every session being followed (roadmap 3.4); the job hooks only make it sooner.
    One session that fails to refresh is logged and left for the next round."""
    refreshed = 0
    for session, project, owner in await service.sessions.following():
        try:
            await service.refresh(session, project, owner)
            refreshed += 1
        except Exception as error:
            log.error(
                "session not reconciled",
                extra={"session": str(session.id), "error_type": type(error).__name__},
            )
    return refreshed
