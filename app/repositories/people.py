import uuid

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.database.models import PersonRow


class PeopleRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def upsert(
        self, username: str, display_name: str | None, email: str | None, uid: int, gid: int
    ) -> uuid.UUID:
        """By uid, the stable identity (what owns files on disk); a username renamed in authentik
        follows it."""
        statement = insert(PersonRow).values(
            username=username, display_name=display_name, email=email, uid=uid, gid=gid
        )
        statement = statement.on_conflict_do_update(
            index_elements=[PersonRow.uid],
            set_={"username": username, "display_name": display_name, "email": email, "gid": gid},
        ).returning(PersonRow.id)
        return (await self.db.execute(statement)).scalar_one()

    async def by_username(self, username: str) -> PersonRow | None:
        return await self.db.scalar(select(PersonRow).where(PersonRow.username == username))
