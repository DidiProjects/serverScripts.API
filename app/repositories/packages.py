import uuid

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.database.models import PackageListRow

RUNTIMES = ("r", "python", "node")


class PackageListRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def lists(self, project_id: uuid.UUID | None) -> dict[str, list[str]]:
        """The project's lists per runtime, each falling back to the admin's default (project_id
        NULL) where the project has none."""
        rows = await self.db.execute(
            select(PackageListRow.project_id, PackageListRow.runtime, PackageListRow.packages).where(
                (PackageListRow.project_id.is_(None)) | (PackageListRow.project_id == project_id)
            )
        )
        defaults: dict[str, list[str]] = {}
        own: dict[str, list[str]] = {}
        for owner, runtime, packages in rows.tuples().all():
            (own if owner is not None else defaults)[runtime] = packages
        return {runtime: own.get(runtime, defaults.get(runtime, [])) for runtime in RUNTIMES}

    async def replace(
        self, project_id: uuid.UUID | None, runtime: str, packages: list[str], by: uuid.UUID | None
    ) -> None:
        statement = insert(PackageListRow).values(
            project_id=project_id, runtime=runtime, packages=packages, updated_by=by
        )
        await self.db.execute(
            statement.on_conflict_do_update(
                index_elements=[PackageListRow.project_id, PackageListRow.runtime],
                set_={"packages": packages, "updated_by": by, "updated_at": func.now()},
            )
        )
