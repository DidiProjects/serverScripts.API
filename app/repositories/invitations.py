import uuid
from datetime import datetime

from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.database.models import PersonRow, ProjectInvitationRow, ProjectRow

Row = ProjectInvitationRow


def _open(now: datetime):
    """Not accepted, declined, revoked or expired."""
    return (
        Row.accepted_at.is_(None),
        Row.declined_at.is_(None),
        Row.revoked_at.is_(None),
        Row.expires_at > now,
    )


class InvitationRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def create(
        self,
        project_id: uuid.UUID,
        invited_by: uuid.UUID,
        expires_at: datetime,
        email: str | None = None,
        username: str | None = None,
        token_hash: str | None = None,
    ) -> Row:
        return (
            await self.db.execute(
                insert(Row)
                .values(
                    project_id=project_id,
                    email=email,
                    username=username,
                    token_hash=token_hash,
                    invited_by=invited_by,
                    expires_at=expires_at,
                )
                .returning(Row)
            )
        ).scalar_one()

    async def pending(self, project_id: uuid.UUID, now: datetime) -> list[tuple[Row, PersonRow | None]]:
        """A project's open invitations, newest first, each with who invited."""
        rows = await self.db.execute(
            select(Row, PersonRow)
            .outerjoin(PersonRow, PersonRow.id == Row.invited_by)
            .where(Row.project_id == project_id, *_open(now))
            .order_by(Row.created_at.desc())
        )
        return [(invitation, person) for invitation, person in rows.all()]

    async def pending_for(
        self, project_id: uuid.UUID, now: datetime, email: str | None = None, username: str | None = None
    ) -> Row | None:
        target = Row.email == email if email is not None else Row.username == username
        return await self.db.scalar(select(Row).where(Row.project_id == project_id, target, *_open(now)))

    async def inbox(
        self, username: str, email: str | None, now: datetime
    ) -> list[tuple[Row, ProjectRow, PersonRow | None]]:
        """Open invitations to this person, by username or by their e-mail, of active projects."""
        to_me = [Row.username == username]
        if email:
            to_me.append(Row.email == email)
        rows = await self.db.execute(
            select(Row, ProjectRow, PersonRow)
            .join(ProjectRow, ProjectRow.id == Row.project_id)
            .outerjoin(PersonRow, PersonRow.id == Row.invited_by)
            .where(or_(*to_me), ProjectRow.state == "active", *_open(now))
            .order_by(Row.created_at.desc())
        )
        return [(invitation, project, by) for invitation, project, by in rows.all()]

    async def sent_since(self, person_id: uuid.UUID, since: datetime) -> int:
        return await self.db.scalar(
            select(func.count()).where(Row.invited_by == person_id, Row.created_at >= since)
        )

    async def _one(self, condition) -> tuple[Row, ProjectRow, PersonRow | None] | None:
        """The invitation, its project and who invited, locked for the answer; any state."""
        row = (
            await self.db.execute(
                select(Row, ProjectRow, PersonRow)
                .join(ProjectRow, ProjectRow.id == Row.project_id)
                .outerjoin(PersonRow, PersonRow.id == Row.invited_by)
                .where(condition)
                .with_for_update(of=Row)
            )
        ).first()
        return (row[0], row[1], row[2]) if row else None

    async def by_hash(self, token_hash: str):
        return await self._one(Row.token_hash == token_hash)

    async def by_id(self, invitation_id: uuid.UUID):
        return await self._one(Row.id == invitation_id)

    async def revoke(self, project_id: uuid.UUID, invitation_id: uuid.UUID, now: datetime) -> bool:
        result = await self.db.execute(
            update(Row)
            .where(Row.id == invitation_id, Row.project_id == project_id, *_open(now))
            .values(revoked_at=now)
        )
        return result.rowcount > 0

    async def accept(self, invitation_id: uuid.UUID, person_id: uuid.UUID, now: datetime) -> None:
        await self.db.execute(
            update(Row).where(Row.id == invitation_id).values(accepted_at=now, accepted_by=person_id)
        )

    async def decline(self, invitation_id: uuid.UUID, now: datetime) -> None:
        await self.db.execute(update(Row).where(Row.id == invitation_id).values(declined_at=now))

    async def revoke_all(self, project_id: uuid.UUID, now: datetime) -> None:
        await self.db.execute(
            update(Row)
            .where(
                Row.project_id == project_id,
                Row.accepted_at.is_(None),
                Row.declined_at.is_(None),
                Row.revoked_at.is_(None),
            )
            .values(revoked_at=now)
        )
