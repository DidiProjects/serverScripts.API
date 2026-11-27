from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.database.models import ProjectMemberRow, ProjectRow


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
