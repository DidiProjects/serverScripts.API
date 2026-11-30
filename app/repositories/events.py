from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class EventRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def latest_id(self) -> int:
        return int(await self.db.scalar(text("SELECT coalesce(max(id), 0) FROM events_outbox")))

    async def after(self, last_id: int, since: datetime, limit: int = 500) -> list[dict[str, Any]]:
        rows = await self.db.execute(
            text(
                "SELECT id, type, audience, payload FROM events_outbox "
                "WHERE id > :last AND at >= :since ORDER BY id LIMIT :limit"
            ),
            {"last": last_id, "since": since, "limit": limit},
        )
        return [dict(row._mapping) for row in rows]
