"""Service sessions as the admin sees them: those not ended (queue, server) and those that ended
(history), with the service that asked and the option it got."""

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.database.models import ClientRow, ServiceImageRow, ServiceSessionRow

LIMIT = 200


class ServiceSessionRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def open(self) -> list[tuple[ServiceSessionRow, ServiceImageRow, str]]:
        rows = await self.db.execute(
            select(ServiceSessionRow, ServiceImageRow, ClientRow.name)
            .join(ServiceImageRow, ServiceImageRow.id == ServiceSessionRow.image_id)
            .join(ClientRow, ClientRow.id == ServiceSessionRow.client_id)
            .where(ServiceSessionRow.state != "ended")
            .order_by(ServiceSessionRow.created_at)
        )
        return list(rows.tuples().all())

    async def by_state(self) -> dict[str, int]:
        rows = await self.db.execute(
            select(ServiceSessionRow.state, func.count())
            .where(ServiceSessionRow.state != "ended")
            .group_by(ServiceSessionRow.state)
        )
        return {state: count for state, count in rows.tuples().all()}

    async def ended(
        self, since: datetime | None, until: datetime | None
    ) -> list[tuple[ServiceSessionRow, ServiceImageRow, str]]:
        at = func.coalesce(ServiceSessionRow.started_at, ServiceSessionRow.created_at)
        conditions = [ServiceSessionRow.state == "ended"]
        if since is not None:
            conditions.append(at >= since)
        if until is not None:
            conditions.append(at < until)
        rows = await self.db.execute(
            select(ServiceSessionRow, ServiceImageRow, ClientRow.name)
            .join(ServiceImageRow, ServiceImageRow.id == ServiceSessionRow.image_id)
            .join(ClientRow, ClientRow.id == ServiceSessionRow.client_id)
            .where(*conditions)
            .order_by(at.desc())
            .limit(LIMIT)
        )
        return list(rows.tuples().all())
