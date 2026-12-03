import uuid
from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.database.models import PersonRow, ProjectInvitationRow, ProjectRow


class InvitationRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def create(
        self, project_id: uuid.UUID, email: str, token_hash: str, invited_by: uuid.UUID, expires_at: datetime
    ) -> ProjectInvitationRow:
        return (
            await self.db.execute(
                insert(ProjectInvitationRow)
                .values(
                    project_id=project_id,
                    email=email,
                    token_hash=token_hash,
                    invited_by=invited_by,
                    expires_at=expires_at,
                )
                .returning(ProjectInvitationRow)
            )
        ).scalar_one()

    async def pending(
        self, project_id: uuid.UUID, now: datetime
    ) -> list[tuple[ProjectInvitationRow, PersonRow | None]]:
        """Not accepted, revoked or expired, newest first, each with who invited."""
        rows = await self.db.execute(
            select(ProjectInvitationRow, PersonRow)
            .outerjoin(PersonRow, PersonRow.id == ProjectInvitationRow.invited_by)
            .where(
                ProjectInvitationRow.project_id == project_id,
                ProjectInvitationRow.accepted_at.is_(None),
                ProjectInvitationRow.revoked_at.is_(None),
                ProjectInvitationRow.expires_at > now,
            )
            .order_by(ProjectInvitationRow.created_at.desc())
        )
        return [(invitation, person) for invitation, person in rows.all()]

    async def pending_for(
        self, project_id: uuid.UUID, email: str, now: datetime
    ) -> ProjectInvitationRow | None:
        return await self.db.scalar(
            select(ProjectInvitationRow).where(
                ProjectInvitationRow.project_id == project_id,
                ProjectInvitationRow.email == email,
                ProjectInvitationRow.accepted_at.is_(None),
                ProjectInvitationRow.revoked_at.is_(None),
                ProjectInvitationRow.expires_at > now,
            )
        )

    async def sent_since(self, person_id: uuid.UUID, since: datetime) -> int:
        return await self.db.scalar(
            select(func.count()).where(
                ProjectInvitationRow.invited_by == person_id, ProjectInvitationRow.created_at >= since
            )
        )

    async def by_hash(
        self, token_hash: str
    ) -> tuple[ProjectInvitationRow, ProjectRow, PersonRow | None] | None:
        """The invitation, its project and who invited; any state (the caller decides)."""
        row = (
            await self.db.execute(
                select(ProjectInvitationRow, ProjectRow, PersonRow)
                .join(ProjectRow, ProjectRow.id == ProjectInvitationRow.project_id)
                .outerjoin(PersonRow, PersonRow.id == ProjectInvitationRow.invited_by)
                .where(ProjectInvitationRow.token_hash == token_hash)
                .with_for_update(of=ProjectInvitationRow)
            )
        ).first()
        return (row[0], row[1], row[2]) if row else None

    async def revoke(self, project_id: uuid.UUID, invitation_id: uuid.UUID, now: datetime) -> bool:
        result = await self.db.execute(
            update(ProjectInvitationRow)
            .where(
                ProjectInvitationRow.id == invitation_id,
                ProjectInvitationRow.project_id == project_id,
                ProjectInvitationRow.accepted_at.is_(None),
                ProjectInvitationRow.revoked_at.is_(None),
            )
            .values(revoked_at=now)
        )
        return result.rowcount > 0

    async def accept(self, invitation_id: uuid.UUID, person_id: uuid.UUID, now: datetime) -> None:
        await self.db.execute(
            update(ProjectInvitationRow)
            .where(ProjectInvitationRow.id == invitation_id)
            .values(accepted_at=now, accepted_by=person_id)
        )

    async def revoke_all(self, project_id: uuid.UUID, now: datetime) -> None:
        await self.db.execute(
            update(ProjectInvitationRow)
            .where(
                ProjectInvitationRow.project_id == project_id,
                ProjectInvitationRow.accepted_at.is_(None),
                ProjectInvitationRow.revoked_at.is_(None),
            )
            .values(revoked_at=now)
        )
