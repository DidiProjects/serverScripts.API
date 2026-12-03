import uuid
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select, update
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

    async def member_slugs(self, username: str) -> frozenset[str]:
        """The active projects `username` is a member of."""
        rows = await self.db.scalars(
            select(ProjectRow.slug)
            .join(ProjectMemberRow, ProjectMemberRow.project_id == ProjectRow.id)
            .join(PersonRow, PersonRow.id == ProjectMemberRow.person_id)
            .where(PersonRow.username == username, ProjectRow.state == "active")
        )
        return frozenset(rows)

    async def membership_count(self, person_id: uuid.UUID) -> int:
        """Projects not closed the person is in (a closing one still counts until it is gone)."""
        return await self.db.scalar(
            select(func.count())
            .select_from(ProjectMemberRow)
            .join(ProjectRow, ProjectRow.id == ProjectMemberRow.project_id)
            .where(ProjectMemberRow.person_id == person_id, ProjectRow.state != "closed")
        )

    async def slug_in_use(self, slug: str) -> bool:
        return bool(
            await self.db.scalar(
                select(func.count()).where(ProjectRow.slug == slug, ProjectRow.state != "closed")
            )
        )

    async def create(self, **values) -> uuid.UUID:
        return (
            await self.db.execute(insert(ProjectRow).values(**values).returning(ProjectRow.id))
        ).scalar_one()

    async def add_member(self, project_id: uuid.UUID, person_id: uuid.UUID, now: datetime) -> None:
        await self.db.execute(
            insert(ProjectMemberRow)
            .values(project_id=project_id, person_id=person_id, synced_at=now)
            .on_conflict_do_nothing()
        )

    async def remove_member(self, project_id: uuid.UUID, person_id: uuid.UUID) -> None:
        await self.db.execute(
            delete(ProjectMemberRow).where(
                ProjectMemberRow.project_id == project_id, ProjectMemberRow.person_id == person_id
            )
        )

    async def with_group(self) -> list[ProjectRow]:
        """Active projects whose mirror group the API keeps in authentik."""
        rows = await self.db.scalars(
            select(ProjectRow).where(ProjectRow.state == "active", ProjectRow.authentik_group.is_not(None))
        )
        return list(rows)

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

    async def storage_pending(self) -> list[ProjectRow]:
        """Active projects whose key and encrypted folder are not made yet, oldest first."""
        rows = await self.db.scalars(
            select(ProjectRow)
            .where(ProjectRow.storage_ready_at.is_(None), ProjectRow.state == "active")
            .order_by(ProjectRow.created_at)
        )
        return list(rows)

    async def storage_ready(self) -> list[ProjectRow]:
        rows = await self.db.scalars(
            select(ProjectRow).where(ProjectRow.storage_ready_at.is_not(None), ProjectRow.state == "active")
        )
        return list(rows)

    async def mark_storage_ready(self, project_id: uuid.UUID, now: datetime) -> None:
        await self.db.execute(
            update(ProjectRow).where(ProjectRow.id == project_id).values(storage_ready_at=now)
        )

    async def set_used_bytes(self, project_id: uuid.UUID, used: int) -> None:
        await self.db.execute(update(ProjectRow).where(ProjectRow.id == project_id).values(used_bytes=used))

    async def all_active(self) -> list[tuple[ProjectRow, int]]:
        """Every active project, by slug, with its synced member count (the admin's list)."""
        members = (
            select(func.count())
            .where(ProjectMemberRow.project_id == ProjectRow.id)
            .correlate(ProjectRow)
            .scalar_subquery()
        )
        rows = await self.db.execute(
            select(ProjectRow, members)
            .where(ProjectRow.state == "active")
            .order_by(ProjectRow.slug)
            .execution_options(populate_existing=True)
        )
        return [(project, count) for project, count in rows.all()]

    async def update(self, project_id: uuid.UUID, **values) -> None:
        await self.db.execute(update(ProjectRow).where(ProjectRow.id == project_id).values(**values))

    async def touch(self, project_id: uuid.UUID, now: datetime, retention: timedelta) -> None:
        """A session used the project: its retention starts again (never shortened)."""
        await self.db.execute(
            update(ProjectRow)
            .where(ProjectRow.id == project_id)
            .values(
                last_used_at=now,
                expires_at=func.greatest(ProjectRow.expires_at, now + retention),
                retention_warned_at=None,
            )
        )

    async def expiring(self, until: datetime) -> list[ProjectRow]:
        """Active projects whose expiry is at or before `until`, soonest first."""
        rows = await self.db.scalars(
            select(ProjectRow)
            .where(ProjectRow.state == "active", ProjectRow.expires_at <= until)
            .order_by(ProjectRow.expires_at)
        )
        return list(rows)
