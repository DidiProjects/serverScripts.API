from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.database.models import AdminSettingRow


class SettingsRepository:
    """Product limits the admin edits (admin_settings), seeded by the first migration."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def all(self) -> dict[str, Any]:
        rows = await self.db.execute(select(AdminSettingRow.key, AdminSettingRow.value))
        return dict(rows.tuples().all())
