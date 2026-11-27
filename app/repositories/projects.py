import uuid
from datetime import datetime

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.infrastructure.database.models import PersonRow, ProjectMemberRow, ProjectRow

log = get_logger(__name__)


class ProjectRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def active_by_slug(self, slug: str) -> ProjectRow | None:
        return await self.db.scalar(
            select(ProjectRow).where(ProjectRow.slug == slug, ProjectRow.state == "active")
        )

    async def active_with_member_counts(self, slugs: frozenset[str]) -> list[tuple[ProjectRow, int]]:
        """The active projects among `slugs`, by name, each with its synced member count."""
        if not slugs:
            return []
        members = (
            select(func.count())
            .where(ProjectMemberRow.project_id == ProjectRow.id)
            .correlate(ProjectRow)
            .scalar_subquery()
        )
        rows = await self.db.execute(
            select(ProjectRow, members)
            .where(ProjectRow.slug.in_(slugs), ProjectRow.state == "active")
            .order_by(ProjectRow.name)
        )
        return [(project, count) for project, count in rows.all()]

    async def members(self, project_id: uuid.UUID) -> list[PersonRow]:
        rows = await self.db.scalars(
            select(PersonRow)
            .join(ProjectMemberRow, ProjectMemberRow.person_id == PersonRow.id)
            .where(ProjectMemberRow.project_id == project_id)
            .order_by(PersonRow.display_name, PersonRow.username)
        )
        return list(rows)

    async def ensure(
        self, slug: str, name: str, kind: str, gid: int, quota_bytes: int, expires_at: datetime
    ) -> tuple[uuid.UUID, bool]:
        """The project's id, creating it when new; (id, created). An existing project keeps its
        gid: the folder on disk belongs to it, so a change in authentik is reported, not applied."""
        existing = await self.db.scalar(select(ProjectRow).where(ProjectRow.slug == slug))
        if existing is not None:
            if existing.gid != gid:
                log.warning("project gid differs from authentik's; kept", extra={"project": slug})
            if existing.name != name:
                existing.name = name
            return existing.id, False
        statement = (
            insert(ProjectRow)
            .values(slug=slug, name=name, kind=kind, gid=gid, quota_bytes=quota_bytes, expires_at=expires_at)
            .returning(ProjectRow.id)
        )
        return (await self.db.execute(statement)).scalar_one(), True

    async def replace_members(
        self, project_id: uuid.UUID, person_ids: list[uuid.UUID], now: datetime
    ) -> None:
        await self.db.execute(delete(ProjectMemberRow).where(ProjectMemberRow.project_id == project_id))
        if person_ids:
            await self.db.execute(
                insert(ProjectMemberRow).values(
                    [
                        {"project_id": project_id, "person_id": p, "synced_at": now}
                        for p in dict.fromkeys(person_ids)
                    ]
                )
            )
