"""Uploads with tus 1.0 (roadmap 2.2): create, resume, send a part, give up.

The quota is checked before any byte is accepted. The destination goes to the storage-gateway
with the upload and is kept inside the project; the database holds only its hash. When the last
part arrives the gateway moves the file into place (never over an existing one) and the audit
records its hash, size and sha256.
"""

import base64
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import InvalidRequest, NotFound, QuotaExceeded
from app.core.principal import Person
from app.infrastructure.database.models import ProjectRow, UploadRow
from app.integrations.openbao.client import KeyStore
from app.integrations.storage_gateway.port import GatewayRefused, StorageGateway
from app.repositories.people import PeopleRepository
from app.services.audit import Actor, AuditService, path_hash
from app.services.files import refused

MAX_PART = 16 * 1024 * 1024
LIFETIME = timedelta(hours=24)


def destination(metadata: str | None) -> str:
    """The `path` of a tus Upload-Metadata header ("key base64,key base64")."""
    for item in (metadata or "").split(","):
        key, _, value = item.strip().partition(" ")
        if key == "path":
            try:
                path = base64.b64decode(value, validate=True).decode()
            except ValueError:
                break
            if path:
                return path
    raise InvalidRequest("Upload-Metadata precisa de path (base64).")


class UploadService:
    def __init__(
        self,
        db: AsyncSession,
        gateway: StorageGateway,
        people: PeopleRepository,
        audit: AuditService,
        keys: KeyStore,
    ):
        self.db = db
        self.gateway = gateway
        self.people = people
        self.audit = audit
        self.keys = keys

    # The project's key goes with every call: the gateway opens an encrypted project only for it.
    async def _call(self, op: str, slug: str, username: str, **fields):
        return await self.gateway.call(op, slug, username, key=await self.keys.get(slug), **fields)

    async def _append(self, slug: str, username: str, upload_id: str, offset: int, data: bytes) -> int:
        return await self.gateway.append(
            slug, username, upload_id, offset, data, key=await self.keys.get(slug)
        )

    async def _person_id(self, person: Person) -> uuid.UUID:
        row = await self.people.by_username(person.username)
        if row is None:
            raise NotFound()
        return row.id

    async def create(self, project: ProjectRow, person: Person, length: int, path: str) -> uuid.UUID:
        if length < 0:
            raise InvalidRequest("Upload-Length inválido.")
        # Uploads still in progress count too: their bytes are already promised.
        reserved = sum(
            (await self.db.scalars(select(UploadRow.length).where(UploadRow.project_id == project.id))).all()
        )
        if project.used_bytes + reserved + length > project.quota_bytes:
            raise QuotaExceeded(quota=project.quota_bytes, used=project.used_bytes)
        person_id = await self._person_id(person)
        upload_id = uuid.uuid4()
        try:
            await self._call(
                "upload_open",
                project.slug,
                person.username,
                upload_id=str(upload_id),
                dest=path,
                length=length,
            )
        except GatewayRefused as error:
            raise refused(error) from None
        now = datetime.now(UTC)
        self.db.add(
            UploadRow(
                id=upload_id,
                project_id=project.id,
                person_id=person_id,
                length=length,
                path_hash=path_hash(project.slug, path),
                expires_at=now + LIFETIME,
            )
        )
        return upload_id

    async def _own(self, project: ProjectRow, person: Person, upload_id: uuid.UUID) -> UploadRow:
        upload = await self.db.get(UploadRow, upload_id)
        # Only the person who started it continues it; anyone else sees nothing.
        if (
            upload is None
            or upload.project_id != project.id
            or upload.person_id != await self._person_id(person)
        ):
            raise NotFound()
        return upload

    async def status(self, project: ProjectRow, person: Person, upload_id: uuid.UUID) -> tuple[int, int]:
        upload = await self._own(project, person, upload_id)
        try:
            reply = await self._call("upload_status", project.slug, person.username, upload_id=str(upload_id))
        except GatewayRefused as error:
            raise refused(error) from None
        return reply["offset"], upload.length

    async def append(
        self, project: ProjectRow, person: Person, upload_id: uuid.UUID, offset: int, data: bytes
    ):
        """Returns the new offset; the last part also commits the file."""
        upload = await self._own(project, person, upload_id)
        if offset + len(data) > upload.length:
            raise InvalidRequest("A parte passa do tamanho declarado.")
        try:
            new_offset = await self._append(project.slug, person.username, str(upload_id), offset, data)
            if new_offset < upload.length:
                return new_offset
            done = await self._call("upload_commit", project.slug, person.username, upload_id=str(upload_id))
            usage = await self._call("usage", project.slug, person.username)
        except GatewayRefused as error:
            raise refused(error) from None
        await self.db.execute(
            update(ProjectRow).where(ProjectRow.id == project.id).values(used_bytes=usage["bytes"])
        )
        await self.audit.record(
            Actor("person", upload.person_id),
            "file.uploaded",
            project_id=project.id,
            target_kind="file",
            target_ref=upload.path_hash,
            size_bytes=done["size"],
            details={"sha256": done["sha256"]},
        )
        await self.db.execute(delete(UploadRow).where(UploadRow.id == upload_id))
        return new_offset

    async def abort(self, project: ProjectRow, person: Person, upload_id: uuid.UUID) -> None:
        await self._own(project, person, upload_id)
        try:
            await self._call("upload_abort", project.slug, person.username, upload_id=str(upload_id))
        except GatewayRefused as error:
            raise refused(error) from None
        await self.db.execute(delete(UploadRow).where(UploadRow.id == upload_id))
