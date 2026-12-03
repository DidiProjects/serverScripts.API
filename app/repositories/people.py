import uuid

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.database.models import PersonRow


class PeopleRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def upsert(
        self,
        username: str,
        display_name: str | None,
        email: str | None,
        uid: int,
        gid: int,
        authentik_pk: int | None = None,
    ) -> uuid.UUID:
        """By uid, the stable identity (what owns files on disk); a username renamed in authentik
        follows it."""
        values = {"username": username, "display_name": display_name, "email": email, "gid": gid}
        if authentik_pk is not None:
            values["authentik_pk"] = authentik_pk
        statement = insert(PersonRow).values(uid=uid, **values)
        statement = statement.on_conflict_do_update(index_elements=[PersonRow.uid], set_=values).returning(
            PersonRow.id
        )
        return (await self.db.execute(statement)).scalar_one()

    async def by_username(self, username: str) -> PersonRow | None:
        return await self.db.scalar(select(PersonRow).where(PersonRow.username == username))

    async def usernames_by_uid(self, uids: set[int]) -> dict[int, str]:
        if not uids:
            return {}
        rows = await self.db.execute(select(PersonRow.uid, PersonRow.username).where(PersonRow.uid.in_(uids)))
        return dict(rows.tuples().all())
