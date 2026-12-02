import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import Range
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.session_state import LIVE
from app.infrastructure.database.models import PersonRow, ProjectRow, SessionRow


class LockTaken(Exception):
    """The project's lock (sessions_project_lock) refused the session."""


class SessionRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def live_count_for(self, person_id: uuid.UUID) -> int:
        return await self.db.scalar(
            select(func.count()).where(
                SessionRow.person_id == person_id, SessionRow.state.in_([s.value for s in LIVE])
            )
        )

    async def holder(
        self, project_id: uuid.UUID, start: datetime, end: datetime
    ) -> tuple[SessionRow, PersonRow] | None:
        """The live session that overlaps [start, end) in the project, with its person."""
        row = await self.db.execute(
            select(SessionRow, PersonRow)
            .join(PersonRow, PersonRow.id == SessionRow.person_id)
            .where(
                SessionRow.project_id == project_id,
                SessionRow.state.in_([s.value for s in LIVE]),
                text("sessions.period && tstzrange(:start, :end)").bindparams(start=start, end=end),
            )
            .limit(1)
        )
        return row.tuples().first()

    async def locked_periods(
        self, project_id: uuid.UUID, start: datetime, end: datetime, besides: uuid.UUID | None = None
    ) -> list[tuple[datetime, datetime]]:
        """The periods the project's live sessions (but `besides`) hold within [start, end): the
        project's lock."""
        rows = await self.db.scalars(
            select(SessionRow.period).where(
                SessionRow.project_id == project_id,
                SessionRow.id != besides if besides else True,
                SessionRow.state.in_([s.value for s in LIVE]),
                text("sessions.period && tstzrange(:start, :end)").bindparams(start=start, end=end),
            )
        )
        return [(period.lower, period.upper) for period in rows]

    async def create(self, values: dict[str, Any], start: datetime, end: datetime) -> SessionRow:
        """Inserts the session first in its transaction; a refused one rolls that transaction back,
        so callers must not have written anything before it."""
        session = SessionRow(**values, period=Range(start, end, bounds="[)"))
        self.db.add(session)
        try:
            await self.db.flush()
        except IntegrityError as error:
            await self.db.rollback()
            if "sessions_project_lock" in str(error.orig):
                raise LockTaken from error
            raise
        await self.db.refresh(session)
        return session

    async def get(self, session_id: uuid.UUID) -> tuple[SessionRow, ProjectRow, PersonRow] | None:
        row = await self.db.execute(
            select(SessionRow, ProjectRow, PersonRow)
            .join(ProjectRow, ProjectRow.id == SessionRow.project_id)
            .join(PersonRow, PersonRow.id == SessionRow.person_id)
            .where(SessionRow.id == session_id)
        )
        return row.tuples().first()

    async def for_projects(
        self,
        project_slugs: frozenset[str],
        live: bool,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> list[tuple[SessionRow, ProjectRow, PersonRow]]:
        states = [s.value for s in LIVE]
        conditions = [SessionRow.state.in_(states) if live else SessionRow.state.not_in(states)]
        if since is not None:
            conditions.append(SessionRow.created_at >= since)
        if until is not None:
            conditions.append(SessionRow.created_at < until)
        rows = await self.db.execute(
            select(SessionRow, ProjectRow, PersonRow)
            .join(ProjectRow, ProjectRow.id == SessionRow.project_id)
            .join(PersonRow, PersonRow.id == SessionRow.person_id)
            .where(ProjectRow.slug.in_(project_slugs), *conditions)
            .order_by(SessionRow.created_at.desc())
            .limit(200)
        )
        return list(rows.tuples().all())

    async def set(self, session_id: uuid.UUID, **values: Any) -> None:
        await self.db.execute(update(SessionRow).where(SessionRow.id == session_id).values(**values))

    async def by_job(self, job_id: int) -> tuple[SessionRow, ProjectRow, PersonRow] | None:
        row = await self.db.execute(
            select(SessionRow, ProjectRow, PersonRow)
            .join(ProjectRow, ProjectRow.id == SessionRow.project_id)
            .join(PersonRow, PersonRow.id == SessionRow.person_id)
            .where(SessionRow.slurm_job_id == job_id)
        )
        return row.tuples().first()

    async def following(self) -> list[tuple[SessionRow, ProjectRow, PersonRow]]:
        """Live sessions whose job the hub has (or will have) submitted: the ones to reconcile."""
        rows = await self.db.execute(
            select(SessionRow, ProjectRow, PersonRow)
            .join(ProjectRow, ProjectRow.id == SessionRow.project_id)
            .join(PersonRow, PersonRow.id == SessionRow.person_id)
            .where(SessionRow.state.in_(["queued", "starting", "ready", "ending"]))
            .order_by(SessionRow.created_at)
        )
        return list(rows.tuples().all())

    async def scheduled_due(self, until: datetime) -> list[tuple[SessionRow, ProjectRow, PersonRow]]:
        """Scheduled sessions whose start is at or before `until`: the ones to start preparing."""
        rows = await self.db.execute(
            select(SessionRow, ProjectRow, PersonRow)
            .join(ProjectRow, ProjectRow.id == SessionRow.project_id)
            .join(PersonRow, PersonRow.id == SessionRow.person_id)
            .where(
                SessionRow.state == "scheduled",
                text("lower(sessions.period) <= :until").bindparams(until=until),
            )
            .order_by(text("lower(sessions.period)"))
        )
        return list(rows.tuples().all())

    async def scheduled_hours(self, person_id: uuid.UUID, start: datetime, end: datetime) -> float:
        """Hours of the person's scheduled sessions starting in [start, end), cancelled ones aside."""
        total = await self.db.scalar(
            select(func.coalesce(func.sum(SessionRow.hours), 0)).where(
                SessionRow.person_id == person_id,
                SessionRow.mode == "scheduled",
                SessionRow.state != "cancelled",
                text("lower(sessions.period) >= :start AND lower(sessions.period) < :end").bindparams(
                    start=start, end=end
                ),
            )
        )
        return float(total)

    async def running_by_other(self, project_id: uuid.UUID, username: str) -> PersonRow | None:
        """The person of a session running in the project (its job started) who is not `username`."""
        return await self.db.scalar(
            select(PersonRow)
            .join(SessionRow, SessionRow.person_id == PersonRow.id)
            .where(
                SessionRow.project_id == project_id,
                SessionRow.state.in_(["starting", "ready", "ending"]),
                PersonRow.username != username,
            )
            .limit(1)
        )

    async def ending_by(self, until: datetime) -> list[tuple[SessionRow, ProjectRow, PersonRow]]:
        """Open sessions whose end is at or before `until`: the ones to warn."""
        rows = await self.db.execute(
            select(SessionRow, ProjectRow, PersonRow)
            .join(ProjectRow, ProjectRow.id == SessionRow.project_id)
            .join(PersonRow, PersonRow.id == SessionRow.person_id)
            .where(SessionRow.state.in_(["starting", "ready"]), SessionRow.ends_at <= until)
            .order_by(SessionRow.ends_at)
        )
        return list(rows.tuples().all())

    async def ready(self) -> list[tuple[SessionRow, ProjectRow, PersonRow]]:
        """Sessions with their IDE open: the ones whose inactivity is counted."""
        rows = await self.db.execute(
            select(SessionRow, ProjectRow, PersonRow)
            .join(ProjectRow, ProjectRow.id == SessionRow.project_id)
            .join(PersonRow, PersonRow.id == SessionRow.person_id)
            .where(SessionRow.state == "ready")
            .order_by(SessionRow.created_at)
        )
        return list(rows.tuples().all())

    async def usage_due(self, since: datetime) -> list[SessionRow]:
        """Ended sessions with a job whose usage is still unknown, ended after `since`."""
        rows = await self.db.scalars(
            select(SessionRow)
            .where(
                SessionRow.state == "ended",
                SessionRow.slurm_job_id.is_not(None),
                SessionRow.usage_max_mem_mb.is_(None),
                SessionRow.ended_at > since,
            )
            .order_by(SessionRow.ended_at)
            .limit(100)
        )
        return list(rows)

    async def live(self) -> list[tuple[SessionRow, ProjectRow, PersonRow]]:
        """Every live session of the platform, the admin's queue."""
        rows = await self.db.execute(
            select(SessionRow, ProjectRow, PersonRow)
            .join(ProjectRow, ProjectRow.id == SessionRow.project_id)
            .join(PersonRow, PersonRow.id == SessionRow.person_id)
            .where(SessionRow.state.in_([s.value for s in LIVE]))
            .order_by(SessionRow.created_at)
        )
        return list(rows.tuples().all())
