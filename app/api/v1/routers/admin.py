"""/v1/admin (roadmap 6.1): the server, the full queue, pause, and anyone's session or job. The
admin group and a second factor (require_admin); metadata only."""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends

from app.api.v1.dependencies import Admin, Db
from app.api.v1.integrations import get_hub, get_mailer, get_slurm, get_storage_gateway
from app.core.config import get_settings
from app.domain.schemas.admin import (
    AdminExtend,
    AdminProject,
    AdminQueue,
    ClassChange,
    ClassesChange,
    ClassLimit,
    IdeImage,
    ProjectChange,
    Server,
    SettingsView,
)
from app.domain.schemas.packages import PackageLists, PackageListUpdate, Runtime
from app.domain.schemas.sessions import Session
from app.integrations.jupyterhub.port import Hub
from app.integrations.mail.port import Mailer
from app.integrations.slurm.port import Slurm
from app.integrations.storage_gateway.port import StorageGateway
from app.repositories.packages import PackageListRepository
from app.repositories.people import PeopleRepository
from app.repositories.projects import ProjectRepository
from app.services.admin import AdminService
from app.services.admin_projects import AdminProjects
from app.services.audit import AuditService
from app.services.sessions import build_session_service

router = APIRouter(prefix="/v1/admin", tags=["admin"])


def admin_service(
    db: Db,
    hub: Annotated[Hub, Depends(get_hub)],
    slurm: Annotated[Slurm, Depends(get_slurm)],
    mailer: Annotated[Mailer, Depends(get_mailer)],
) -> AdminService:
    return AdminService(build_session_service(db, hub, slurm, mailer=mailer))


Service = Annotated[AdminService, Depends(admin_service)]


async def _session(service: AdminService, session_id: uuid.UUID) -> Session:
    session, project, owner = await service.sessions.sessions.get(session_id)
    return service.sessions.view(session, project, owner, None)


@router.get("/server")
async def server(admin: Admin, service: Service) -> Server:
    return await service.server()


@router.post("/server/pause", status_code=204)
async def pause(admin: Admin, service: Service) -> None:
    await service.pause(admin, True)


@router.post("/server/resume", status_code=204)
async def resume(admin: Admin, service: Service) -> None:
    await service.pause(admin, False)


@router.get("/queue")
async def queue(admin: Admin, service: Service) -> AdminQueue:
    return await service.queue()


@router.post("/sessions/{session_id}/end")
async def end_session(session_id: uuid.UUID, admin: Admin, service: Service) -> Session:
    await service.end_session(admin, session_id)
    return await _session(service, session_id)


@router.post("/sessions/{session_id}/extend")
async def extend_session(session_id: uuid.UUID, body: AdminExtend, admin: Admin, service: Service) -> Session:
    await service.extend_session(admin, session_id, body.hours)
    return await _session(service, session_id)


@router.post("/jobs/{job_id}/class", status_code=204)
async def change_class(job_id: int, body: ClassChange, admin: Admin, service: Service) -> None:
    await service.set_class(admin, job_id, body.job_class)


@router.get("/settings")
async def settings(admin: Admin, service: Service) -> SettingsView:
    return SettingsView(settings=await service.editable_settings())


@router.put("/settings")
async def change_settings(body: dict[str, Any], admin: Admin, service: Service) -> SettingsView:
    return SettingsView(settings=await service.change_settings(admin, body))


@router.get("/classes")
async def classes(admin: Admin, service: Service) -> list[ClassLimit]:
    return await service.classes()


@router.put("/classes")
async def change_classes(body: ClassesChange, admin: Admin, service: Service) -> list[ClassLimit]:
    return await service.change_classes(admin, dict(body.limits))


def admin_projects(db: Db, gateway: Annotated[StorageGateway, Depends(get_storage_gateway)]) -> AdminProjects:
    return AdminProjects(
        ProjectRepository(db), PeopleRepository(db), AuditService(db), gateway, PackageListRepository(db)
    )


Projects = Annotated[AdminProjects, Depends(admin_projects)]


@router.get("/projects")
async def projects(admin: Admin, service: Projects) -> list[AdminProject]:
    return await service.list()


@router.put("/projects/{slug}")
async def change_project(slug: str, body: ProjectChange, admin: Admin, service: Projects) -> AdminProject:
    return await service.change(admin, slug, body)


@router.put("/package-defaults/{runtime}")
async def replace_default_list(
    runtime: Runtime, body: PackageListUpdate, admin: Admin, service: Projects
) -> PackageLists:
    return PackageLists(**await service.replace_default_list(admin, runtime, body.packages))


@router.get("/images")
async def images(admin: Admin) -> list[IdeImage]:
    return [IdeImage(ide=ide, image=image) for ide, image in sorted(get_settings().IDE_IMAGES.items())]
