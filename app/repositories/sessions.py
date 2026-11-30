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
        self, project_id: uuid.UUID, start: datetime, end: datetime
    ) -> list[tuple[datetime, datetime]]:
        """The periods the project's live sessions hold within [start, end) (the project's lock)."""
        rows = await self.db.scalars(
            select(SessionRow.period).where(
                SessionRow.project_id == project_id,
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
        self, project_slugs: frozenset[str], live: bool
    ) -> list[tuple[SessionRow, ProjectRow, PersonRow]]:
        states = [s.value for s in LIVE]
        condition = SessionRow.state.in_(states) if live else SessionRow.state.not_in(states)
        rows = await self.db.execute(
            select(SessionRow, ProjectRow, PersonRow)
            .join(ProjectRow, ProjectRow.id == SessionRow.project_id)
            .join(PersonRow, PersonRow.id == SessionRow.person_id)
            .where(ProjectRow.slug.in_(project_slugs), condition)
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
