import uuid
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession


class RepoTaken(Exception):
    """The repository is already linked to the project."""


class RepoRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def of(self, project_id: uuid.UUID) -> list[dict[str, Any]]:
        rows = await self.db.execute(
            text(
                "SELECT r.id, r.url, r.mode, pe.username AS linked_by, r.created_at FROM project_repos r "
                "LEFT JOIN people pe ON pe.id = r.created_by WHERE r.project_id = :p ORDER BY r.url"
            ),
            {"p": project_id},
        )
        return [dict(row) for row in rows.mappings().all()]

    async def add(self, project_id: uuid.UUID, url: str, mode: str, by: uuid.UUID | None) -> uuid.UUID:
        try:
            async with self.db.begin_nested():
                return await self.db.scalar(
                    text(
                        "INSERT INTO project_repos (project_id, url, mode, created_by) "
                        "VALUES (:p, :url, :mode, :by) RETURNING id"
                    ),
                    {"p": project_id, "url": url, "mode": mode, "by": by},
                )
        except IntegrityError:
            raise RepoTaken from None

    async def get(self, project_id: uuid.UUID, repo_id: uuid.UUID) -> dict[str, Any] | None:
        row = await self.db.execute(
            text("SELECT id, url, mode FROM project_repos WHERE project_id = :p AND id = :id"),
            {"p": project_id, "id": repo_id},
        )
        found = row.mappings().first()
        return dict(found) if found else None

    async def remove(self, repo_id: uuid.UUID) -> None:
        await self.db.execute(text("DELETE FROM project_repos WHERE id = :id"), {"id": repo_id})

    async def all_active(self) -> list[tuple[str, str, str]]:
        """(project slug, url, mode) of every active project's links: the reconciliation's source."""
        rows = await self.db.execute(
            text(
                "SELECT p.slug, r.url, r.mode FROM project_repos r JOIN projects p ON p.id = r.project_id "
                "WHERE p.state = 'active' ORDER BY p.slug, r.url"
            )
        )
        return [tuple(row) for row in rows.tuples().all()]
