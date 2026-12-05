"""tus 1.0 (core, creation, termination) under /v1/projects/{slug}/uploads (docs/API.md)."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request, Response

from app.api.v1.dependencies import CurrentPerson, Db, MemberProject
from app.api.v1.integrations import get_key_store, get_mailer, get_storage_gateway
from app.core.errors import AppError, InvalidRequest
from app.integrations.mail.port import Mailer
from app.integrations.openbao.client import KeyStore
from app.integrations.storage_gateway.port import StorageGateway
from app.repositories.people import PeopleRepository
from app.repositories.projects import ProjectRepository
from app.services.audit import AuditService
from app.services.notifications import Notifier
from app.services.uploads import MAX_PART, UploadService, destination
from app.services.usage import ProjectUsage

router = APIRouter(prefix="/v1/projects/{slug}/uploads", tags=["uploads"])
TUS = {"Tus-Resumable": "1.0.0"}


class PayloadTooLarge(AppError):
    code, status, title = "payload_too_large", 413, "Parte grande demais"


def service(
    db: Db,
    gateway: Annotated[StorageGateway, Depends(get_storage_gateway)],
    keys: Annotated[KeyStore, Depends(get_key_store)],
    mailer: Annotated[Mailer, Depends(get_mailer)],
) -> UploadService:
    usage = ProjectUsage(ProjectRepository(db), gateway, Notifier(db, mailer))
    return UploadService(db, gateway, PeopleRepository(db), AuditService(db), keys, usage)


Uploads = Annotated[UploadService, Depends(service)]


@router.options("")
async def capabilities() -> Response:
    return Response(
        status_code=204,
        headers={
            **TUS,
            "Tus-Version": "1.0.0",
            "Tus-Extension": "creation,termination",
        },
    )


@router.post("", status_code=201)
async def create(
    project: MemberProject,
    person: CurrentPerson,
    uploads: Uploads,
    db: Db,
    upload_length: Annotated[int, Header()],
    upload_metadata: Annotated[str | None, Header()] = None,
) -> Response:
    upload_id = await uploads.create(project, person, upload_length, destination(upload_metadata))
    await db.commit()
    return Response(
        status_code=201, headers={**TUS, "Location": f"/v1/projects/{project.slug}/uploads/{upload_id}"}
    )


@router.head("/{upload_id}")
async def status(
    upload_id: uuid.UUID, project: MemberProject, person: CurrentPerson, uploads: Uploads
) -> Response:
    offset, length = await uploads.status(project, person, upload_id)
    return Response(
        status_code=200,
        headers={
            **TUS,
            "Upload-Offset": str(offset),
            "Upload-Length": str(length),
            "Cache-Control": "no-store",
        },
    )


@router.patch("/{upload_id}")
async def append(
    upload_id: uuid.UUID,
    request: Request,
    project: MemberProject,
    person: CurrentPerson,
    uploads: Uploads,
    db: Db,
    upload_offset: Annotated[int, Header()],
    content_type: Annotated[str | None, Header()] = None,
) -> Response:
    if content_type != "application/offset+octet-stream":
        raise InvalidRequest("Content-Type precisa ser application/offset+octet-stream.")
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > MAX_PART:
            raise PayloadTooLarge(max_bytes=MAX_PART)
    offset = await uploads.append(project, person, upload_id, upload_offset, bytes(data))
    await db.commit()
    return Response(status_code=204, headers={**TUS, "Upload-Offset": str(offset)})


@router.delete("/{upload_id}")
async def abort(
    upload_id: uuid.UUID, project: MemberProject, person: CurrentPerson, uploads: Uploads, db: Db
) -> Response:
    await uploads.abort(project, person, upload_id)
    await db.commit()
    return Response(status_code=204, headers=TUS)
