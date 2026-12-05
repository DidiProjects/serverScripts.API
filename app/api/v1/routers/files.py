from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.api.v1.dependencies import CurrentPerson, Db, MemberProject
from app.api.v1.integrations import get_key_store, get_mailer, get_storage_gateway
from app.domain.schemas.files import (
    Count,
    DeleteRequest,
    FileListing,
    FolderRequest,
    MoveRequest,
    RenameRequest,
)
from app.integrations.mail.port import Mailer
from app.integrations.openbao.client import KeyStore
from app.integrations.storage_gateway.port import StorageGateway
from app.repositories.people import PeopleRepository
from app.repositories.projects import ProjectRepository
from app.repositories.sessions import SessionRepository
from app.services.audit import AuditService
from app.services.files import FileService
from app.services.notifications import Notifier
from app.services.usage import ProjectUsage

router = APIRouter(prefix="/v1/projects/{slug}/files", tags=["files"])


def service(
    db: Db,
    gateway: Annotated[StorageGateway, Depends(get_storage_gateway)],
    keys: Annotated[KeyStore, Depends(get_key_store)],
    mailer: Annotated[Mailer, Depends(get_mailer)],
) -> FileService:
    usage = ProjectUsage(ProjectRepository(db), gateway, Notifier(db, mailer))
    return FileService(gateway, PeopleRepository(db), AuditService(db), SessionRepository(db), keys, usage)


Files = Annotated[FileService, Depends(service)]


@router.get("")
async def list_files(
    project: MemberProject,
    person: CurrentPerson,
    files: Files,
    path: Annotated[str, Query(max_length=4096)] = "",
) -> FileListing:
    return await files.list(project, person, path)


@router.post("/folders", status_code=201)
async def create_folder(
    body: FolderRequest, project: MemberProject, person: CurrentPerson, files: Files, db: Db
) -> dict:
    await files.mkdir(project, person, body.path)
    await db.commit()
    return {}


@router.post("/rename")
async def rename(
    body: RenameRequest, project: MemberProject, person: CurrentPerson, files: Files, db: Db
) -> dict:
    await files.rename(project, person, body.path, body.new_name)
    await db.commit()
    return {}


@router.post("/move")
async def move(
    body: MoveRequest, project: MemberProject, person: CurrentPerson, files: Files, db: Db
) -> Count:
    count = await files.move(project, person, body.paths, body.to)
    await db.commit()
    return Count(count=count)


@router.post("/delete")
async def delete(
    body: DeleteRequest, project: MemberProject, person: CurrentPerson, files: Files, db: Db
) -> Count:
    count = await files.delete(project, person, body.paths)
    await db.commit()
    return Count(count=count)
