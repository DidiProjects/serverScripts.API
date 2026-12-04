"""GET /v1/sessions/availability (roadmap 4.1): loads Slurm's and the database's picture and hands
it to the pure calculation (domain/availability.py)."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.core.errors import LimitExceeded, PlatformUnavailable
from app.core.logging import get_logger
from app.domain.availability import Asap, Hold, Platform, Request, Window, asap, free_through, windows
from app.infrastructure.database.models import ProjectRow
from app.integrations.slurm.port import Slurm, SlurmError
from app.repositories.sessions import SessionRepository
from app.repositories.settings import SettingsRepository

log = get_logger(__name__)

SESSION_PARTITION = "ide"
# Jobs that hold their cores now; a pending one holds nothing yet.
HOLDING = {"RUNNING", "CONFIGURING", "COMPLETING", "SUSPENDED"}
MAX_DAYS = 14


def window_holds(window: dict | None, start: datetime, end: datetime) -> list[Hold]:
    """The AI batches' daily window (admin_settings llm.window, roadmap 6.2) as one hold per day
    between `start` and `end`: Slurm lists only the next occurrence of a daily reservation, and
    the search looks up to 14 days ahead."""
    if not window:
        return []
    hour, minute = (int(part) for part in window["start"].split(":"))
    day = start.astimezone(UTC).replace(hour=hour, minute=minute, second=0, microsecond=0) - timedelta(days=1)
    holds = []
    while day < end:
        if day + timedelta(hours=window["hours"]) > start:
            holds.append(Hold(day, day + timedelta(hours=window["hours"]), window["cpus"], "reservation"))
        day += timedelta(days=1)
    return holds


@dataclass(frozen=True)
class Availability:
    asap: Asap
    windows: list[Window]
    slot_minutes: int


class AvailabilityService:
    def __init__(self, slurm: Slurm, sessions: SessionRepository, settings: SettingsRepository) -> None:
        self.slurm = slurm
        self.sessions = sessions
        self.settings = settings

    async def find(
        self,
        project: ProjectRow,
        cpus: int,
        hours: float,
        start: datetime | None,
        days: int,
        now: datetime | None = None,
    ) -> Availability:
        now = now or datetime.now(UTC)
        limits = await self.settings.all()
        cpu_range, hour_range = limits["session.cpus"], limits["session.hours"]
        if (
            not cpu_range["min"] <= cpus <= cpu_range["max"]
            or not hour_range["min"] <= hours <= hour_range["max"]
            or not 1 <= days <= MAX_DAYS
        ):
            raise LimitExceeded(
                cpus=[cpu_range["min"], cpu_range["max"]],
                hours=[hour_range["min"], hour_range["max"]],
                days=[1, MAX_DAYS],
            )
        lead = limits["schedule.lead_minutes"]
        slot = timedelta(minutes=limits["schedule.slot_minutes"])
        window_start = max(start or now, now)
        window_end = window_start + timedelta(days=days)
        duration = timedelta(hours=hours)
        try:
            node_cpus = (await self.slurm.partition_size(SESSION_PARTITION)).cpus
            reservations = await self.slurm.reservations()
            jobs = await self.slurm.list_jobs()
        except SlurmError as error:
            log.warning("availability: slurm unavailable", extra={"error": str(error)})
            raise PlatformUnavailable("Não foi possível consultar a agenda agora; tente de novo.") from None
        holds = [Hold(r.start, r.end, r.cpus, "reservation") for r in reservations if r.end > now]
        holds += window_holds(limits.get("llm.window"), now, window_end + duration)
        holds += [
            Hold(now, job.end_time, job.cpus, "job")
            for job in jobs
            if job.state in HOLDING and job.cpus and job.end_time and job.end_time > now
        ]
        locks = await self.sessions.locked_periods(project.id, now, window_end + duration)
        platform = Platform(
            node_cpus=node_cpus,
            reserve_slack_cpus=limits["schedule.reserve_slack"]["cpus"],
            asap_slack_cpus=limits["schedule.asap_slack"]["cpus"],
            slot=slot,
            lead_min=timedelta(minutes=lead["min"]),
            lead_max=timedelta(minutes=lead["max"]),
        )
        request = Request(cpus=cpus, duration=duration, window_start=window_start, window_end=window_end)
        return Availability(
            asap=asap(request, platform, holds, locks, now),
            windows=windows(request, platform, holds, locks, now),
            slot_minutes=limits["schedule.slot_minutes"],
        )

    async def can_start(
        self, project: ProjectRow, cpus: int, hours: float, start: datetime, now: datetime | None = None
    ) -> bool:
        """Whether a scheduled session may start exactly at `start` (a slot boundary)."""
        found = await self.find(project, cpus, hours, start, 1, now)
        slot = timedelta(minutes=found.slot_minutes)
        return any(
            w.start <= start < w.end and (start - w.start) % slot == timedelta(0) for w in found.windows
        )

    async def can_extend(
        self, project: ProjectRow, session_id, job_id: int, cpus: int, start: datetime, end: datetime
    ) -> bool:
        """Whether a running session (job `job_id`) may go on from `start` to `end`: no other
        session of the project then, and its cores not promised to a reservation or still held by
        another job."""
        if await self.sessions.locked_periods(project.id, start, end, besides=session_id):
            return False
        try:
            node_cpus = (await self.slurm.partition_size(SESSION_PARTITION)).cpus
            reservations = await self.slurm.reservations()
            jobs = await self.slurm.list_jobs()
        except SlurmError as error:
            log.warning("extension: slurm unavailable", extra={"error": str(error)})
            raise PlatformUnavailable("Não foi possível consultar a agenda agora; tente de novo.") from None
        holds = [Hold(r.start, r.end, r.cpus, "reservation") for r in reservations]
        holds += [
            Hold(start, job.end_time, job.cpus, "job")
            for job in jobs
            if job.job_id != job_id and job.state in HOLDING and job.cpus and job.end_time
        ]
        holds += window_holds((await self.settings.all()).get("llm.window"), start, end)
        return free_through(node_cpus, holds, cpus, start, end)

    async def can_reserve(
        self, cpus: int, start: datetime, end: datetime, now: datetime | None = None
    ) -> bool:
        """Whether a service may hold `cpus` cores from `start` to `end`: the node's cores minus
        reservations (booked sessions, other services, the AI window), running jobs and the slack
        scheduling always leaves free (ARQUITETURA 8.1)."""
        now = now or datetime.now(UTC)
        limits = await self.settings.all()
        try:
            node_cpus = (await self.slurm.partition_size(SESSION_PARTITION)).cpus
            reservations = await self.slurm.reservations()
            jobs = await self.slurm.list_jobs()
        except SlurmError as error:
            log.warning("reservation: slurm unavailable", extra={"error": str(error)})
            raise PlatformUnavailable("Não foi possível consultar a agenda agora; tente de novo.") from None
        holds = [Hold(r.start, r.end, r.cpus, "reservation") for r in reservations if r.end > now]
        holds += [
            Hold(now, job.end_time, job.cpus, "job")
            for job in jobs
            if job.state in HOLDING and job.cpus and job.end_time and job.end_time > now
        ]
        holds += window_holds(limits.get("llm.window"), start, end)
        slack = limits["schedule.reserve_slack"]["cpus"]
        return free_through(node_cpus - slack, holds, cpus, start, end)
