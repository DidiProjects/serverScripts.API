"""What ran on the server, for the admin's history: people's sessions, the services' AI batches and
their reservations. Metadata only, never a file name."""

from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.database.models import (
    ClientRow,
    LlmBatchRow,
    PersonRow,
    ProjectRow,
    ReservationRow,
    SessionRow,
)

LIMIT = 200


def _between(column: Any, since: datetime | None, until: datetime | None) -> list[Any]:
    conditions = []
    if since is not None:
        conditions.append(column >= since)
    if until is not None:
        conditions.append(column < until)
    return conditions


class HistoryRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def sessions(
        self, since: datetime | None, until: datetime | None
    ) -> list[tuple[SessionRow, ProjectRow, PersonRow]]:
        at = func.coalesce(SessionRow.started_at, SessionRow.created_at)
        rows = await self.db.execute(
            select(SessionRow, ProjectRow, PersonRow)
            .join(ProjectRow, ProjectRow.id == SessionRow.project_id)
            .join(PersonRow, PersonRow.id == SessionRow.person_id)
            .where(SessionRow.state == "ended", *_between(at, since, until))
            .order_by(at.desc())
            .limit(LIMIT)
        )
        return list(rows.tuples().all())

    async def batches(self, since: datetime | None, until: datetime | None) -> list[tuple[LlmBatchRow, str]]:
        at = func.coalesce(LlmBatchRow.run_started_at, LlmBatchRow.created_at)
        rows = await self.db.execute(
            select(LlmBatchRow, ClientRow.name)
            .join(ClientRow, ClientRow.id == LlmBatchRow.client_id)
            .where(*_between(at, since, until))
            .order_by(at.desc())
            .limit(LIMIT)
        )
        return list(rows.tuples().all())

    async def reservations(
        self, since: datetime | None, until: datetime | None
    ) -> list[tuple[ReservationRow, str]]:
        at = func.lower(ReservationRow.period)
        rows = await self.db.execute(
            select(ReservationRow, ClientRow.name)
            .join(ClientRow, ClientRow.id == ReservationRow.client_id)
            .where(ReservationRow.kind == "client", *_between(at, since, until))
            .order_by(at.desc())
            .limit(LIMIT)
        )
        return list(rows.tuples().all())
