import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import Range
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.database.models import ClientRow, ReservationRow


class ClientRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def by_authentik_id(self, client_id: str) -> ClientRow | None:
        return await self.db.scalar(select(ClientRow).where(ClientRow.authentik_client_id == client_id))

    async def get(self, client_id: uuid.UUID) -> ClientRow | None:
        return await self.db.scalar(
            select(ClientRow).where(ClientRow.id == client_id).execution_options(populate_existing=True)
        )

    async def all(self) -> list[ClientRow]:
        return list(await self.db.scalars(select(ClientRow).order_by(ClientRow.name)))

    async def create(self, **values: Any) -> ClientRow:
        row = ClientRow(**values)
        self.db.add(row)
        await self.db.flush()
        await self.db.refresh(row)
        return row

    async def update(self, client_id: uuid.UUID, **values: Any) -> None:
        await self.db.execute(update(ClientRow).where(ClientRow.id == client_id).values(**values))

    async def reservations(self, client_id: uuid.UUID | None) -> list[ReservationRow]:
        statement = select(ReservationRow).where(
            ReservationRow.kind == "client", ReservationRow.state == "active"
        )
        if client_id is not None:
            statement = statement.where(ReservationRow.client_id == client_id)
        return list(await self.db.scalars(statement.order_by(text("lower(period)"))))

    async def reservation(self, reservation_id: uuid.UUID) -> ReservationRow | None:
        return await self.db.scalar(
            select(ReservationRow)
            .where(ReservationRow.id == reservation_id)
            .execution_options(populate_existing=True)
        )

    async def add_reservation(self, **values: Any) -> ReservationRow:
        start, end = values.pop("start"), values.pop("end")
        row = ReservationRow(**values, period=Range(start, end, bounds="[)"))
        self.db.add(row)
        await self.db.flush()
        await self.db.refresh(row)
        return row

    async def set_reservation(self, reservation_id: uuid.UUID, **values: Any) -> None:
        await self.db.execute(
            update(ReservationRow).where(ReservationRow.id == reservation_id).values(**values)
        )

    async def booked_hours(self, client_id: uuid.UUID, start: datetime, end: datetime) -> float:
        """Hours of the client's active reservations starting in [start, end)."""
        total = await self.db.scalar(
            select(
                func.coalesce(
                    func.sum(func.extract("epoch", text("upper(period) - lower(period)")) / 3600), 0
                )
            ).where(
                ReservationRow.client_id == client_id,
                ReservationRow.state == "active",
                text("lower(period) >= :start AND lower(period) < :end").bindparams(start=start, end=end),
            )
        )
        return float(total)
