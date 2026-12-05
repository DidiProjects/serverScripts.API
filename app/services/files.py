"""Files of a project (roadmap 2.1), always through the storage-gateway as the person. The API
never holds a file's bytes in a response: there is no read (CLAUDE.md). The audit gets the path's
hash and counts, never a name."""

from datetime import UTC, datetime

from app.core.errors import (
    AppError,
    Forbidden,
    InvalidPath,
    NotFound,
    ProjectInUse,
    ProjectPreparing,
    QuotaExceeded,
)
from app.core.logging import get_logger
from app.core.principal import Person
from app.domain.schemas.files import FileItem, FileListing
from app.infrastructure.database.models import ProjectRow
from app.integrations.openbao.client import KeyStore
from app.integrations.storage_gateway.port import GatewayRefused, StorageGateway
from app.repositories.people import PeopleRepository
from app.repositories.sessions import SessionRepository
from app.services.audit import Actor, AuditService, path_hash
from app.services.usage import ProjectUsage

log = get_logger(__name__)


class AlreadyExists(AppError):
    code, status, title = "already_exists", 409, "Já existe"


class OffsetMismatch(AppError):
    code, status, title = "offset_mismatch", 409, "A parte não continua de onde o envio parou"


class StorageUnavailable(AppError):
    code, status, title = "platform_unavailable", 503, "Plataforma indisponível"


_PREPARING = "O projeto está sendo preparado; os arquivos aparecem em instantes."


def refused(error: GatewayRefused) -> AppError:
    match error.code:
        case "not_member":
            # The API already checked membership: sssd has not caught up with authentik yet.
            return ProjectPreparing(_PREPARING)
        case "not_found":
            return NotFound()
        case "exists":
            return AlreadyExists("Já existe um arquivo ou pasta com esse nome.")
        case "invalid_path":
            return InvalidPath()
        case "forbidden":
            return Forbidden("O sistema de arquivos não permite essa operação.")
        case "offset_mismatch":
            return OffsetMismatch()
        case "no_space" | "too_large":
            return QuotaExceeded()
    log.error("storage-gateway failed", extra={"code": error.code})
    return StorageUnavailable("Os arquivos não responderam agora; tente de novo.")


class FileService:
    def __init__(
        self,
        gateway: StorageGateway,
        people: PeopleRepository,
        audit: AuditService,
        sessions: SessionRepository,
        keys: KeyStore,
        usage: ProjectUsage,
    ) -> None:
        self.gateway = gateway
        self.people = people
        self.audit = audit
        self.sessions = sessions
        self.keys = keys
        self.usage = usage

    async def _not_in_another_session(self, project: ProjectRow, person: Person) -> None:
        """Decision 12.17: while someone else's session runs in the project, the others may still
        upload and make folders, but not rename, move or delete what that session may be using."""
        other = await self.sessions.running_by_other(project.id, person.username)
        if other is not None:
            raise ProjectInUse(
                "Outra pessoa está com uma sessão neste projeto; envios continuam, mas renomear, mover"
                " e apagar esperam o fim dela.",
                by=other.display_name or other.username,
            )

    async def _call(self, op: str, project: ProjectRow, person: Person, **fields):
        if project.storage_ready_at is None:
            # The worker makes the folder within a minute of the project (services/storage.py).
            raise ProjectPreparing(_PREPARING)
        key = await self.keys.get(project.slug)
        try:
            return await self.gateway.call(op, project.slug, person.username, key=key, **fields)
        except GatewayRefused as error:
            raise refused(error) from None

    async def _audit(self, person: Person, action: str, project: ProjectRow, paths: list[str]) -> None:
        row = await self.people.by_username(person.username)
        await self.audit.record(
            Actor("person", row.id if row else None),
            action,
            project_id=project.id,
            target_kind="file",
            target_ref=path_hash(project.slug, paths[0]),
            details={"count": len(paths)},
        )

    async def list(self, project: ProjectRow, person: Person, path: str) -> FileListing:
        reply = await self._call("list", project, person, path=path)
        names = await self.people.usernames_by_uid({entry["uid"] for entry in reply["entries"]})
        items = [
            FileItem(
                name=entry["name"],
                type=entry["type"],
                size=entry["size"],
                modified_at=datetime.fromtimestamp(entry["mtime"], UTC),
                modified_by=names.get(entry["uid"]),
            )
            for entry in reply["entries"]
            if entry["type"] in ("file", "dir")
        ]
        return FileListing(path=path, items=items)

    async def mkdir(self, project: ProjectRow, person: Person, path: str) -> None:
        await self._call("mkdir", project, person, path=path)
        await self._audit(person, "file.folder_created", project, [path])

    async def rename(self, project: ProjectRow, person: Person, path: str, new_name: str) -> None:
        await self._not_in_another_session(project, person)
        await self._call("rename", project, person, path=path, new_name=new_name)
        await self._audit(person, "file.renamed", project, [path])

    async def move(self, project: ProjectRow, person: Person, paths: list[str], to: str) -> int:
        await self._not_in_another_session(project, person)
        reply = await self._call("move", project, person, paths=paths, to=to)
        await self._audit(person, "file.moved", project, paths)
        return reply.get("moved", len(paths))

    async def delete(self, project: ProjectRow, person: Person, paths: list[str]) -> int:
        await self._not_in_another_session(project, person)
        reply = await self._call("delete", project, person, paths=paths)
        await self._audit(person, "file.deleted", project, paths)
        await self.usage.measure(project)
        return reply.get("deleted", len(paths))
