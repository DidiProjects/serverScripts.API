import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.database.models import AdminSettingRow


class SettingsRepository:
    """Product limits the admin edits (admin_settings), seeded by the first migration."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def all(self) -> dict[str, Any]:
        rows = await self.db.execute(select(AdminSettingRow.key, AdminSettingRow.value))
        return dict(rows.tuples().all())

    async def set(self, key: str, value: Any, by: uuid.UUID | None) -> None:
        statement = insert(AdminSettingRow).values(key=key, value=value, updated_by=by)
        await self.db.execute(
            statement.on_conflict_do_update(
                index_elements=[AdminSettingRow.key],
                set_={"value": statement.excluded.value, "updated_by": by, "updated_at": func.now()},
            )
        )
