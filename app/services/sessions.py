"""Sessions "as soon as possible" (roadmap 3.3): ask, follow and end.

Asking checks the limits, takes the project's lock (the database's exclusion constraint decides,
not this code) and starts the project's named server in the hub, which submits the job as the
person. Following reads the hub and Slurm and moves the session through domain/session_state.py;
until the worker reconciles in the background (3.4), reading a session refreshes it.
"""

import uuid
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from urllib.parse import quote

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import Range
from sqlalchemy.exc import IntegrityError

from app.core.errors import (
    CannotExtend,
    Forbidden,
    InternetNotAllowed,
    InvalidRequest,
    LimitExceeded,
    NotFound,
    PlatformUnavailable,
    ProjectLocked,
    ServerPaused,
    SlotTaken,
    TooManySessions,
    WeeklyHoursExceeded,
)
from app.core.logging import get_logger
from app.core.principal import Person
from app.domain.availability import align_up
from app.domain.packages import invalid_names, normalized
from app.domain.schemas.sessions import Idle, ProjectRef, Queue, Session, SessionRequest, Usage
from app.domain.session_state import TERMINAL, EndReason, Event, InvalidTransition, State, next_state
from app.domain.usage import oversized
from app.infrastructure.database.models import PersonRow, ProjectRow, SessionRow
from app.integrations.job_activity import JobActivity, JobActivityFiles
from app.integrations.jupyterhub.port import Hub, HubError
from app.integrations.mail.port import Mailer
from app.integrations.prep_status import PrepStatus, PrepStatusFiles
from app.integrations.slurm.port import JobSpec, Slurm, SlurmError
from app.repositories.packages import PackageListRepository
from app.repositories.people import PeopleRepository
from app.repositories.projects import ProjectRepository
from app.repositories.sessions import LockTaken, SessionRepository
from app.repositories.settings import SettingsRepository
from app.services.audit import Actor, AuditService
from app.services.availability import AvailabilityService
from app.services.emails import END_REASONS
from app.services.node import session_node
from app.services.notifications import Notifier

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
# pg_advisory_xact_lock key shared by every scheduling transaction (ARQUITETURA 8.1).
SCHEDULE_LOCK = 0x5C4ED
# How long before its start a scheduled session is prepared (plan: 30 min).
PREP_LEAD = timedelta(minutes=30)
# The people are in Brazil, without daylight saving since 2019: e-mails show their time. A fixed
# offset, so the image needs no time zone database.
SHOWN_ZONE = timezone(timedelta(hours=-3))
_FAILED = {"FAILED", "NODE_FAIL", "BOOT_FAIL", "OUT_OF_MEMORY"}
# Reasons a pending job never leaves the queue by itself: job 27 asked for more cores than the node
# had and sat in BadConstraints for 8 h, read "na fila" (2026-12-04).
NEVER_STARTS = frozenset(
    {"BadConstraints", "PartitionConfig", "PartitionNodeLimit", "PartitionTimeLimit", "InvalidQOS"}
)
# Warnings before a session's end, in minutes (ARQUITETURA, section 6); the 30 one also e-mails.
END_WARNINGS = (30, 5)
# A job that leaves this close to its end time ended by it (Slurm's own bookkeeping lags a little).
END_GRACE = timedelta(minutes=2)
# How long after its end a session's usage is still looked for in accounting.
USAGE_WINDOW = timedelta(hours=24)


class SessionService:
    def __init__(
        self,
        sessions: SessionRepository,
        people: PeopleRepository,
        settings: SettingsRepository,
        audit: AuditService,
        hub: Hub,
        slurm: Slurm,
        hub_public_url: str,
        packages: PackageListRepository,
        prep: PrepStatus,
        prep_logs_dir: str,
        notifier: Notifier,
    ) -> None:
        self.notifier = notifier
        self.packages = packages
        self.prep = prep
        self.prep_logs_dir = prep_logs_dir.rstrip("/")
        self.sessions = sessions
        self.people = people
        self.settings = settings
        self.audit = audit
        self.hub = hub
        self.slurm = slurm
        self.hub_public_url = hub_public_url.rstrip("/")

    # --- asking ---------------------------------------------------------------------------------

    async def request(
        self, person: Person, project: ProjectRow, request: SessionRequest, now: datetime | None = None
    ):
        now = now or datetime.now(UTC)
        limits = await self.settings.all()
        if limits.get("server.paused"):
            raise ServerPaused("O servidor está pausado pelo administrador; tente mais tarde.")
        if request.gpus:
            raise LimitExceeded(gpus=[0, 0])
        cpus, hours = limits["session.cpus"], limits["session.hours"]
        node = await session_node(self.slurm)
        # Never more than the node has: a 16-core job on the 14-core node waited forever (2026-12-04).
        top = min(cpus["max"], node.cpus)
        if not cpus["min"] <= request.cpus <= top or not hours["min"] <= request.hours <= hours["max"]:
            raise LimitExceeded(cpus=[cpus["min"], top], hours=[hours["min"], hours["max"]])
        memory_mb = request.cpus * node.memory_mb_per_cpu
        row = await self.people.by_username(person.username)
        if row is None:
            raise Forbidden("Sua conta ainda está sendo preparada; tente de novo em alguns minutos.")
        if await self.sessions.live_count_for(row.id) >= limits["session.max_concurrent_per_person"]:
            raise TooManySessions(limit=limits["session.max_concurrent_per_person"])

        if request.internet and not project.internet_access:
            raise InternetNotAllowed("O administrador não liberou internet para este projeto.")

        lists = await self._lists(project, request)
        if request.mode == "scheduled":
            return await self._schedule(row, project, request, lists, limits, memory_mb, now)
        preparing = any(lists.values())
        end = now + timedelta(hours=request.hours)
        values = {
            "project_id": project.id,
            "person_id": row.id,
            "ide": request.ide,
            "cpus": request.cpus,
            "memory_mb": memory_mb,
            "hours": Decimal(str(request.hours)),
            "mode": "asap",
            "internet": request.internet,
            "state": (State.PREPARING if preparing else State.QUEUED).value,
            "prep_state": "running" if preparing else None,
            "hub_server": project.slug,
            "packages": lists,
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
            details={
                "ide": request.ide,
                "cpus": request.cpus,
                "hours": request.hours,
                "internet": request.internet,
            },
        )
        await self.sessions.db.commit()

        if preparing:
            await self._submit_prep(session, project, person.username, lists, limits["prep.limits"], now)
        else:
            await self._start_ide(session, project, person.username, now)
        return session

    async def _schedule(
        self,
        row: PersonRow,
        project: ProjectRow,
        request: SessionRequest,
        lists,
        limits,
        memory_mb: int,
        now: datetime,
    ) -> SessionRow:
        """A guaranteed time (ARQUITETURA 8.1): under the global scheduling lock, the period is
        checked again, the session inserted (the project's lock decides) and the cores reserved in
        Slurm for the person alone; if Slurm refuses, nothing stays."""
        if request.start is None or request.start.tzinfo is None:
            raise InvalidRequest("Informe o início, com fuso horário.")
        start = request.start.astimezone(UTC)
        slot = timedelta(minutes=limits["schedule.slot_minutes"])
        lead = limits["schedule.lead_minutes"]
        if (
            align_up(start, slot) != start
            or start < now + timedelta(minutes=lead["min"])
            or start > now + timedelta(minutes=lead["max"])
        ):
            raise InvalidRequest(
                "O início precisa cair num bloco de 30 min, com a antecedência permitida.",
                slot_minutes=limits["schedule.slot_minutes"],
                lead_minutes=[lead["min"], lead["max"]],
            )
        end = start + timedelta(hours=request.hours)
        db = self.sessions.db
        await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": SCHEDULE_LOCK})
        week = (start - timedelta(days=start.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
        weekly = limits["schedule.weekly_hours_per_person"]
        booked = await self.sessions.scheduled_hours(row.id, week, week + timedelta(days=7))
        if booked + request.hours > weekly:
            raise WeeklyHoursExceeded(limit=weekly, booked=booked)
        holder = await self.sessions.holder(project.id, start, end)
        if holder:
            held, by = holder
            raise ProjectLocked(
                "Outra sessão está aberta ou marcada neste projeto nesse período.",
                locked_by=by.display_name or by.username,
                until=held.period.upper.isoformat(),
            )
        free = AvailabilityService(self.slurm, self.sessions, self.settings)
        if not await free.can_start(project, request.cpus, request.hours, start, now):
            raise SlotTaken("Esse período não está mais livre. Escolha outro.")
        project_id, slug, internet = project.id, project.slug, request.internet
        values = {
            "project_id": project_id,
            "person_id": row.id,
            "ide": request.ide,
            "cpus": request.cpus,
            "memory_mb": memory_mb,
            "hours": Decimal(str(request.hours)),
            "mode": "scheduled",
            "internet": internet,
            "state": State.SCHEDULED.value,
            "expected_start": start,
            "hub_server": slug,
            "packages": lists,
        }
        try:
            session = await self.sessions.create(values, start, end)
        except LockTaken:
            raise ProjectLocked("Outra sessão está aberta ou marcada neste projeto nesse período.") from None
        name = f"sess-{session.id.hex[:16]}"
        try:
            await self.slurm.create_reservation(
                name,
                row.username,
                start,
                int(request.hours * 60),
                request.cpus,
                "ide-net" if internet else "ide",
            )
        except SlurmError as error:
            await db.rollback()
            log.warning("reservation refused", extra={"error": str(error)})
            raise SlotTaken("Esse período não está mais livre. Escolha outro.") from None
        await self.sessions.set(session.id, slurm_reservation=name)
        await self.audit.record(
            Actor("person", row.id),
            "session.scheduled",
            project_id=project_id,
            target_kind="session",
            target_ref=str(session.id),
            details={
                "ide": request.ide,
                "cpus": request.cpus,
                "hours": request.hours,
                "start": start.isoformat(),
            },
        )
        await db.commit()
        return session

    async def start_due(
        self, session: SessionRow, project: ProjectRow, owner: PersonRow, now: datetime
    ) -> None:
        lists = session.packages or {}
        await self._apply(
            session, Event.PREP_DUE, now=now, prep_state="running" if any(lists.values()) else None
        )
        await self.sessions.db.commit()
        if any(lists.values()):
            limits = await self.settings.all()
            await self._submit_prep(session, project, owner.username, lists, limits["prep.limits"], now)
            return
        await self._apply(session, Event.PREP_DONE, now=now)
        await self.sessions.db.commit()
        await self._start_ide(session, project, owner.username, now)

    async def _lists(self, project: ProjectRow, request: SessionRequest) -> dict[str, list[str]]:
        """The lists to prepare: the request's runtimes where it gives them, the project's (or the
        admin's default) for the rest; every name as the platform's installer accepts it."""
        lists = await self.packages.lists(project.id)
        for runtime, names in (request.packages or {}).items():
            lists[runtime] = normalized(names)
        bad = {runtime: invalid_names(runtime, names) for runtime, names in lists.items()}
        if any(bad.values()):
            raise InvalidRequest("Nomes de pacote inválidos.", packages={k: v for k, v in bad.items() if v})
        return lists

    async def _submit_prep(self, session, project, username: str, lists, limits, now: datetime) -> None:
        env = {"PREP_PROJECT": project.slug, "PREP_SESSION": str(session.id), "PREP_IDE": session.ide}
        env.update({f"PREP_{runtime.upper()}": " ".join(names) for runtime, names in lists.items()})
        job = JobSpec(
            name=f"prep-{project.slug}",
            script="#!/bin/bash\nexec /usr/local/libexec/exec/prep.sh",
            partition="prep",
            qos="normal",
            account=f"proj-{project.slug}",
            cpus=limits["cpus"],
            time_limit_minutes=limits["minutes"],
            working_directory="/tmp",  # noqa: S108  (the job's cwd on the node)
            standard_output=f"{self.prep_logs_dir}/{project.slug}/{session.id}.log",
            environment=env,
        )
        try:
            job_id = await self.slurm.submit(job, username)
        except SlurmError as error:
            log.error("preparation not submitted", extra={"error_type": type(error).__name__})
            await self._apply(session, Event.FAILED, now=now)
            await self.sessions.db.commit()
            raise PlatformUnavailable(
                "A fila não aceitou a preparação de pacotes agora; tente de novo."
            ) from None
        await self.sessions.set(session.id, prep_job_id=job_id)
        session.prep_job_id = job_id
        await self.sessions.db.commit()

    async def _start_ide(self, session, project, username: str, now: datetime) -> None:
        options = {
            "ide": session.ide,
            "cpus": session.cpus,
            "hours": float(session.hours),
            "qos": _qos(project, now),
            "account": f"proj-{project.slug}",
            "internet": bool(session.internet),
        }
        if session.slurm_reservation:
            # The job waits in the queue for its reservation, so it can be submitted early.
            options["reservation"] = session.slurm_reservation
        try:
            await self.hub.start(username, project.slug, options)
        except HubError as error:
            log.error("hub refused a session", extra={"error_type": type(error).__name__})
            await self._apply(session, Event.FAILED, now=now)
            await self.sessions.db.commit()
            raise PlatformUnavailable(
                "O servidor de IDEs não aceitou a sessão agora; tente de novo."
            ) from None

    # --- following -------------------------------------------------------------------------------

    async def refresh(
        self, session: SessionRow, project: ProjectRow, owner: PersonRow, now: datetime | None = None
    ):
        """Moves the session by what the hub and Slurm say now."""
        now = now or datetime.now(UTC)
        if State(session.state) in TERMINAL:
            return
        if State(session.state) is State.PREPARING:
            await self._follow_prep(session, project, owner, now)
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
                if reason is None:
                    # Nobody asked it to end: the time ran out only if Slurm says so or the end
                    # time has come. A job lost earlier (the platform's restart killed it, 2026-12-03)
                    # read "o tempo pedido acabou" with 3 h 26 min left.
                    due = session.ends_at is not None and now >= session.ends_at - END_GRACE
                    reason = EndReason.TIME_LIMIT if job.state == "TIMEOUT" or due else EndReason.FAILED
                await self._apply(session, Event.JOB_GONE, reason, now=now)
            await self._tell_ended(session, project, owner)
            return
        if state is State.ENDING:
            if status is None and (job is None or job.state in _FINISHED):
                await self._apply(session, Event.JOB_GONE, EndReason(session.end_reason), now=now)
                await self._tell_ended(session, project, owner)
            return
        if job is not None and job.state == "PENDING" and job.reason in NEVER_STARTS:
            await self._never_starts(session, project, owner, job.reason, now)
            return
        if job is not None and job.state == "PENDING" and job.start_time != session.expected_start:
            await self._estimate_moved(session, project, owner, job.start_time)
        if state is State.QUEUED and job is not None and job.state == "RUNNING":
            started = job.start_time or now
            await self._apply(
                session,
                Event.ALLOCATED,
                now=now,
                started_at=started,
                ends_at=started + timedelta(hours=float(session.hours)),
            )
            await self._touch(project, now)
            state = State.STARTING
        if state is State.STARTING and status is not None and status.ready:
            await self._apply(session, Event.HUB_READY, now=now)
            await self.notifier.event(
                {"project": project.slug},
                "session.ready",
                {"session_id": str(session.id), "project": project.slug, "owner": owner.username},
            )
            await self.notifier.email(
                owner.email, "session_ready", project=project.name, time=_shown(session.ends_at, "%H:%M")
            )

    async def _touch(self, project, now: datetime) -> None:
        """Retention counts from the last use (roadmap 7.3): a session starting or ending."""
        days = (await self.settings.all())["retention.days"]
        await ProjectRepository(self.sessions.db).touch(project.id, now, timedelta(days=days))

    async def _tell_ended(self, session, project, owner) -> None:
        """The members see it end; the person gets an e-mail unless they ended it themselves."""
        if State(session.state) is not State.ENDED:
            return
        if session.started_at is not None:
            await self._touch(project, session.ended_at or datetime.now(UTC))
        await self.notifier.event(
            {"project": project.slug},
            "session.ended",
            {"session_id": str(session.id), "project": project.slug, "reason": session.end_reason},
        )
        if session.end_reason != EndReason.USER.value:
            reason = END_REASONS.get(session.end_reason or "", "a sessão foi encerrada")
            await self.notifier.email(owner.email, "session_ended", project=project.name, reason=reason)

    async def _estimate_moved(self, session, project, owner, estimate: datetime | None) -> None:
        """Slurm's expected start of a queued session changed (roadmap 4.4): the members get an
        event; the person an e-mail once it is at least estimate.notify_earlier_minutes earlier
        than the estimate of the last e-mail (or the first one seen), so a slow drift sends one."""
        previous = session.expected_start
        baseline = session.estimate_baseline or previous or estimate
        values = {"expected_start": estimate, "estimate_baseline": baseline}
        if previous is not None and estimate is not None:
            await self.notifier.event(
                {"project": project.slug},
                "session.estimate_changed",
                {
                    "session_id": str(session.id),
                    "project": project.slug,
                    "expected_start": estimate.isoformat(),
                    "previous": previous.isoformat(),
                    "earlier": estimate < previous,
                },
            )
            minutes = (await self.settings.all())["estimate.notify_earlier_minutes"]
            if baseline - estimate >= timedelta(minutes=minutes):
                local = estimate.astimezone(SHOWN_ZONE).strftime("%d/%m às %H:%M")
                sent = await self.notifier.email(
                    owner.email, "estimate_earlier", project=project.name, date_time=local
                )
                if sent:
                    values["estimate_baseline"] = estimate
        await self.sessions.set(session.id, **values)
        session.expected_start, session.estimate_baseline = estimate, values["estimate_baseline"]

    async def _follow_prep(self, session, project, owner, now: datetime) -> None:
        """Preparation ended (done, partial or failed): the session goes on either way (plan 5.3),
        with the list of what failed, and the IDE is started."""
        job = await self.slurm.get_job(session.prep_job_id, owner.username) if session.prep_job_id else None
        if job is not None and job.state not in _FINISHED:
            return
        status = self.prep.read(project.slug, session.id)
        if status is None or status["state"] == "running":
            # The job ended without a final status (time limit, node lost): nothing is known
            # installed; the session still opens.
            status = {"state": "failed", "failed": []}
        await self._apply(
            session, Event.PREP_DONE, now=now, prep_state=status["state"], prep_failed=status["failed"]
        )
        if status["failed"]:
            names = sorted({f"{failed['package']} ({failed['runtime']})" for failed in status["failed"]})
            await self.notifier.email(
                owner.email, "prep_failed", project=project.name, packages=", ".join(names)
            )
        try:
            await self._start_ide(session, project, owner.username, now)
        except PlatformUnavailable:
            log.error("session failed after its preparation", extra={"session": str(session.id)})

    def preparation(self, session: SessionRow, project: ProjectRow) -> dict | None:
        if session.prep_state is None:
            return None
        if session.prep_state == "running":
            live = self.prep.read(project.slug, session.id)
            if live:
                return live
            return {"state": "running", "total": None, "installed": None, "failed": []}
        return {"state": session.prep_state, "failed": session.prep_failed or []}

    async def end(
        self,
        person: Person,
        session: SessionRow,
        project: ProjectRow,
        owner: PersonRow,
        now: datetime | None = None,
        actor: Actor | None = None,
    ) -> None:
        """By its owner, or by the admin when `actor` is the admin (end reason admin)."""
        now = now or datetime.now(UTC)
        by_admin = actor is not None and actor.kind == "admin"
        if owner.username != person.username and not by_admin:
            raise Forbidden("Só quem abriu a sessão a encerra.")
        state = State(session.state)
        if state in TERMINAL:
            return
        if state is State.SCHEDULED and session.slurm_reservation:
            # The reservation goes first: a cancelled session must not keep holding cores.
            try:
                await self.slurm.delete_reservation(session.slurm_reservation)
            except SlurmError as error:
                log.error("reservation not deleted", extra={"error_type": type(error).__name__})
                raise PlatformUnavailable("Não foi possível cancelar agora; tente de novo.") from None
        try:
            await self.hub.stop(owner.username, project.slug)
        except HubError as error:
            log.error("hub refused to stop a session", extra={"error_type": type(error).__name__})
            raise PlatformUnavailable("Não foi possível encerrar agora; tente de novo.") from None
        if state is State.PREPARING and session.prep_job_id:
            try:
                await self.slurm.cancel(session.prep_job_id, owner.username)
            except SlurmError as error:
                log.error("preparation not cancelled", extra={"error_type": type(error).__name__})
        if state in (State.QUEUED, State.PREPARING, State.SCHEDULED):
            await self._apply(session, Event.CANCEL, now=now)
        else:
            await self._apply(session, Event.END, EndReason.ADMIN if by_admin else EndReason.USER, now=now)
        await self.audit.record(
            actor or Actor("person", owner.id),
            "session.end_requested",
            project_id=project.id,
            target_kind="session",
            target_ref=str(session.id),
        )

    async def _never_starts(
        self, session: SessionRow, project: ProjectRow, owner: PersonRow, reason: str, now: datetime
    ) -> None:
        """A job Slurm will never start ends as failed, with the person told, instead of reading
        "na fila" for hours."""
        log.error("session job can never start", extra={"slurm_reason": reason})
        try:
            await self.hub.stop(owner.username, project.slug)
        except HubError as error:
            # The job stays pending and harmless; the session ends anyway.
            log.error("hub refused to stop a session", extra={"error_type": type(error).__name__})
        await self._apply(session, Event.FAILED, now=now)
        await self.audit.record(
            Actor("platform", None),
            "session.never_starts",
            project_id=project.id,
            target_kind="session",
            target_ref=str(session.id),
            details={"slurm_reason": reason},
        )
        await self._tell_ended(session, project, owner)

    # --- more time, other cores ------------------------------------------------------------------

    async def extend(
        self,
        person: Person,
        session: SessionRow,
        project: ProjectRow,
        owner: PersonRow,
        hours: float,
        actor: Actor | None = None,
    ) -> None:
        """More time for an open session (roadmap 5.1): refused when another session of the project
        or a reservation needs the time or the cores, or past the admin's hours (the admin, as
        `actor`, is not held to them). Under the scheduling lock, so a booking cannot take the
        same period meanwhile."""
        by_admin = actor is not None and actor.kind == "admin"
        if owner.username != person.username and not by_admin:
            raise Forbidden("Só quem abriu a sessão pede mais tempo.")
        limits = await self.settings.all()
        step, allowed = limits["session.extend_step_hours"], limits["session.hours"]
        if hours % step:
            raise InvalidRequest("Peça mais tempo em passos de horas inteiras.", step_hours=step)
        if State(session.state) not in (State.STARTING, State.READY) or not session.ends_at:
            raise CannotExtend("Só uma sessão aberta pode ser estendida.", reason="not_open")
        if session.slurm_reservation:
            # The job runs inside its booking's reservation, which Slurm ends at the booked time.
            raise CannotExtend("Uma sessão marcada termina no horário marcado.", reason="scheduled")
        total = float(session.hours) + hours
        if total > allowed["max"] and not by_admin:
            raise LimitExceeded(hours=[allowed["min"], allowed["max"]])

        db = self.sessions.db
        await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": SCHEDULE_LOCK})
        start, end = session.ends_at, session.ends_at + timedelta(hours=hours)
        free = AvailabilityService(self.slurm, self.sessions, self.settings)
        if not await free.can_extend(project, session.id, session.slurm_job_id, session.cpus, start, end):
            raise CannotExtend("O tempo depois desta sessão já está reservado.", reason="taken")
        session_id, job_id, begin = session.id, session.slurm_job_id, session.period.lower
        try:
            await self.sessions.set(
                session_id,
                period=Range(begin, end, bounds="[)"),
                hours=Decimal(str(total)),
                ends_at=end,
                end_warned=None,
            )
        except IntegrityError:
            await db.rollback()
            raise CannotExtend("O tempo depois desta sessão já está reservado.", reason="taken") from None
        try:
            await self.slurm.set_time_limit(job_id, round(total * 60))
        except SlurmError as error:
            await db.rollback()
            log.error("time limit not raised", extra={"error_type": type(error).__name__})
            raise PlatformUnavailable("Não foi possível estender agora; tente de novo.") from None
        await self.audit.record(
            actor or Actor("person", owner.id),
            "session.extended",
            project_id=project.id,
            target_kind="session",
            target_ref=str(session_id),
            details={"hours": hours, "ends_at": end.isoformat()},
        )
        await db.commit()

    async def resize(
        self, person: Person, session: SessionRow, project: ProjectRow, owner: PersonRow, cpus: int
    ) -> None:
        """Other cores for a session still waiting (roadmap 5.1), e.g. fewer to start sooner. The
        job keeps its place in the queue; one in preparation takes them when it is submitted."""
        if owner.username != person.username:
            raise Forbidden("Só quem abriu a sessão muda os núcleos.")
        limits = (await self.settings.all())["session.cpus"]
        node = await session_node(self.slurm)
        top = min(limits["max"], node.cpus)
        if not limits["min"] <= cpus <= top:
            raise LimitExceeded(cpus=[limits["min"], top])
        if State(session.state) is State.QUEUED:
            await self.refresh(session, project, owner)
        state = State(session.state)
        if state not in (State.PREPARING, State.QUEUED) or (
            state is State.QUEUED and not session.slurm_job_id
        ):
            raise InvalidRequest("Só uma sessão na fila muda de núcleos.")
        if state is State.QUEUED:
            try:
                await self.slurm.set_cpus(session.slurm_job_id, cpus, node.memory_mb_per_cpu, owner.username)
            except SlurmError as error:
                log.warning("cores not changed", extra={"error_type": type(error).__name__})
                raise PlatformUnavailable("A fila não aceitou a mudança agora; tente de novo.") from None
        memory = cpus * node.memory_mb_per_cpu
        await self.sessions.set(session.id, cpus=cpus, memory_mb=memory)
        session.cpus, session.memory_mb = cpus, memory
        await self.audit.record(
            Actor("person", owner.id),
            "session.resized",
            project_id=project.id,
            target_kind="session",
            target_ref=str(session.id),
            details={"cpus": cpus},
        )

    async def warn_end(
        self, session: SessionRow, project: ProjectRow, owner: PersonRow, now: datetime
    ) -> bool:
        """The warning due for an open session near its end, once each: an event for the person
        and, at 30 minutes, an e-mail. The IDE shows its own (the job reads Slurm's end)."""
        left = session.ends_at - now
        if left <= timedelta(0):
            return False
        due = min(m for m in END_WARNINGS if left <= timedelta(minutes=m))
        if session.end_warned is not None and session.end_warned <= due:
            return False
        await self.notifier.event(
            {"person": owner.username},
            "session.ending",
            {
                "session_id": str(session.id),
                "project": project.slug,
                "minutes_left": due,
                "ends_at": session.ends_at.isoformat(),
            },
        )
        if due == END_WARNINGS[0]:
            local = session.ends_at.astimezone(SHOWN_ZONE).strftime("%H:%M")
            await self.notifier.email(
                owner.email, "session_ending", project=project.name, minutes=due, time=local
            )
        await self.sessions.set(session.id, end_warned=due)
        session.end_warned = due
        return True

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

    def _open_url(self, username: str, slug: str, hub_url: str | None) -> str:
        # The hub serves a named server at /user/<person>/<server>/, and the server is the project.
        # Without the hub's own answer (lists read no hub), that path is the address: the session
        # list sent none, so the portal never showed a way into a ready IDE (VM, 2026-12-02).
        path = hub_url or f"/user/{quote(username, safe='')}/{quote(slug, safe='')}/"
        return f"{self.hub_public_url}/{path.lstrip('/')}"

    def view(
        self,
        session: SessionRow,
        project: ProjectRow,
        owner: PersonRow,
        hub_url: str | None,
        idle_rules: tuple[int, int] | None = None,
    ) -> Session:
        state = State(session.state)
        known = session.usage_max_mem_mb is not None and session.usage_avg_cpus is not None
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
            # A booked session waits too: its expected_start is the booked start, which the portal shows.
            queue=Queue(expected_start=session.expected_start)
            if state in (State.QUEUED, State.SCHEDULED)
            else None,
            preparation=self.preparation(session, project),
            starts_at=session.started_at,
            ends_at=session.ends_at,
            ended_at=session.ended_at,
            open_url=self._open_url(owner.username, project.slug, hub_url) if state is State.READY else None,
            idle=Idle(minutes=session.idle_minutes, warn_at=idle_rules[0], end_at=idle_rules[1])
            if state is State.READY and session.idle_minutes and idle_rules
            else None,
            usage=Usage(max_memory_mb=session.usage_max_mem_mb, avg_cpus=float(session.usage_avg_cpus))
            if known
            else None,
            oversized=oversized(
                session.cpus, session.memory_mb, float(session.usage_avg_cpus), session.usage_max_mem_mb
            )
            if known
            else None,
        )

    async def idle_rules(self) -> tuple[int, int]:
        limits = await self.settings.all()
        return limits["idle.warn_minutes"], limits["idle.end_minutes"]

    async def get_visible(self, person: Person, session_id: uuid.UUID):
        found = await self.sessions.get(session_id)
        if found is None or not person.is_member(found[1].slug):
            raise NotFound()
        return found


def _shown(moment: datetime | None, pattern: str) -> str:
    return moment.astimezone(SHOWN_ZONE).strftime(pattern) if moment else "o fim do tempo pedido"


def _qos(project: ProjectRow, now: datetime) -> str:
    if project.project_class == "alta" and (project.class_until is None or project.class_until > now):
        return "alta"
    return "normal"


def build_session_service(
    db, hub: Hub, slurm: Slurm, prep: PrepStatus | None = None, mailer: Mailer | None = None
) -> SessionService:
    from app.api.v1.integrations import get_mailer
    from app.core.config import get_settings

    settings = get_settings()
    return SessionService(
        SessionRepository(db),
        PeopleRepository(db),
        SettingsRepository(db),
        AuditService(db),
        hub,
        slurm,
        settings.JUPYTERHUB_PUBLIC_URL,
        PackageListRepository(db),
        prep if prep is not None else PrepStatusFiles(settings.PREP_LOGS_DIR),
        settings.PREP_LOGS_DIR,
        Notifier(db, mailer if mailer is not None else get_mailer()),
    )


async def start_scheduled(service: SessionService, now: datetime | None = None) -> int:
    """Scheduled sessions within PREP_LEAD of their start (roadmap 4.3): the preparation is
    submitted, or, with nothing to prepare, the IDE's job, which waits for its reservation. One
    that fails is logged and stays for the next round only if it did not move."""
    now = now or datetime.now(UTC)
    started = 0
    for session, project, owner in await service.sessions.scheduled_due(now + PREP_LEAD):
        try:
            await service.start_due(session, project, owner, now)
            started += 1
        except Exception as error:
            log.error(
                "scheduled session not started",
                extra={"session": str(session.id), "error_type": type(error).__name__},
            )
    return started


def _cgroup_cpus(activity: JobActivity, session: SessionRow) -> float:
    """The job cgroup's CPU time (written every 30 s by the activity agent, the last sample kept
    after the end) over the time it ran: every process of the job, those inside Apptainer too."""
    sample = activity.read(session.slurm_job_id) if session.slurm_job_id else None
    if sample is None or session.started_at is None:
        return 0.0
    ran = (sample.at - session.started_at).total_seconds()
    return round(sample.cpu_seconds / ran, 2) if ran > 0 else 0.0


async def usage_report(
    service: SessionService, now: datetime | None = None, activity: JobActivity | None = None
) -> int:
    """Real usage of the sessions that ended (roadmap 5.3), from accounting, which slurmdbd may
    get some time after the job: retried every round for USAGE_WINDOW, then left unknown.

    The average cores is the larger of accounting's and the job cgroup's: in production every
    session read 0 cores in accounting, even one held at 2 cores for a minute (2026-12-03), while
    its memory peak was right; the cgroup counts every process of the job."""
    now = now or datetime.now(UTC)
    if activity is None:
        from app.core.config import get_settings

        activity = JobActivityFiles(get_settings().ACTIVITY_DIR)
    recorded = 0
    for session in await service.sessions.usage_due(now - USAGE_WINDOW):
        try:
            usage = await service.slurm.job_usage(session.slurm_job_id)
        except SlurmError as error:
            log.warning("usage not read", extra={"error_type": type(error).__name__})
            break
        if usage is None:
            continue
        await service.sessions.set(
            session.id,
            usage_max_mem_mb=usage.max_memory_mb,
            usage_avg_cpus=Decimal(str(max(usage.avg_cpus, _cgroup_cpus(activity, session)))),
        )
        recorded += 1
    await service.sessions.db.commit()
    return recorded


async def end_warnings(service: SessionService, now: datetime | None = None) -> int:
    """Warns the open sessions within 30 minutes of their end (roadmap 5.1)."""
    now = now or datetime.now(UTC)
    warned = 0
    for session, project, owner in await service.sessions.ending_by(now + timedelta(minutes=END_WARNINGS[0])):
        try:
            warned += await service.warn_end(session, project, owner, now)
            await service.sessions.db.commit()
        except Exception as error:
            await service.sessions.db.rollback()
            log.error(
                "end warning not sent",
                extra={"session": str(session.id), "error_type": type(error).__name__},
            )
    return warned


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
