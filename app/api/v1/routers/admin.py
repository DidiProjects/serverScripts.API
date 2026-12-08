"""/v1/admin (roadmap 6.1): the server, the full queue, pause, and anyone's session or job. The
admin group and a second factor (require_admin); metadata only."""

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import AwareDatetime

from app.api.v1.dependencies import Admin, Db
from app.api.v1.integrations import (
    get_batch_files,
    get_client_secrets,
    get_hub,
    get_mailer,
    get_service_relay,
    get_slurm,
    get_storage_gateway,
)
from app.api.v1.internal.egress import egress_service
from app.api.v1.routers.projects import Closer, CloseRequest, Closing, close
from app.api.v1.routers.projects import Projects as Membership
from app.core.config import get_settings
from app.core.errors import NotFound
from app.domain.schemas.admin import (
    AdminBatch,
    AdminExtend,
    AdminProject,
    AdminQueue,
    AuditRecord,
    ClassChange,
    ClassesChange,
    ClassLimit,
    ClientChange,
    ClientCreate,
    ClientRegistered,
    ClientView,
    EgressRecord,
    HistoryEntry,
    IdeImage,
    ProjectChange,
    Server,
    ServiceImageChange,
    ServiceImageCreate,
    ServiceImageView,
    ServiceOrder,
    SettingsView,
)
from app.domain.schemas.packages import PackageLists, PackageListUpdate, Runtime
from app.domain.schemas.sessions import Session
from app.integrations.jupyterhub.port import Hub
from app.integrations.llm_files import BatchFiles
from app.integrations.mail.port import Mailer
from app.integrations.openbao.client import KeyStore
from app.integrations.service_relay import ServiceRelay
from app.integrations.slurm.port import Slurm
from app.integrations.storage_gateway.port import StorageGateway
from app.repositories.clients import ClientRepository
from app.repositories.history import HistoryRepository
from app.repositories.packages import PackageListRepository
from app.repositories.people import PeopleRepository
from app.repositories.projects import ProjectRepository
from app.repositories.service_sessions import ServiceSessionRepository
from app.services.admin import AdminService
from app.services.admin_projects import AdminProjects
from app.services.audit import Actor, AuditService
from app.services.clients import AdminClients
from app.services.egress import EgressService
from app.services.history import HistoryService, Kind
from app.services.llm_batches import LlmBatches
from app.services.service_sessions import AdminServiceImages, ServiceSessions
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
    return SettingsView(settings=await service.editable_settings(), node=await service.node())


@router.put("/settings")
async def change_settings(body: dict[str, Any], admin: Admin, service: Service) -> SettingsView:
    return SettingsView(settings=await service.change_settings(admin, body), node=await service.node())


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


Egress = Annotated[EgressService, Depends(egress_service)]


@router.get("/egress/events")
async def egress_events(
    admin: Admin,
    service: Egress,
    session_id: uuid.UUID | None = None,
    decision: Annotated[Literal["allowed", "blocked"] | None, Query()] = None,
    before: Annotated[int | None, Query(gt=0)] = None,
    limit: Annotated[int, Query(gt=0, le=500)] = 100,
) -> list[EgressRecord]:
    """Newest first; `before` (an id) pages back."""
    return [EgressRecord(**row) for row in await service.events(session_id, decision, before, limit)]


@router.get("/audit")
async def audit(
    admin: Admin,
    service: Egress,
    action: Annotated[str | None, Query(max_length=64)] = None,
    project: Annotated[str | None, Query(pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")] = None,
    before: Annotated[int | None, Query(gt=0)] = None,
    limit: Annotated[int, Query(gt=0, le=500)] = 100,
) -> list[AuditRecord]:
    """Newest first. File targets are hashes with their size (the audit never stores names)."""
    return [AuditRecord(**row) for row in await service.audit_log(action, project, before, limit)]


@router.delete("/projects/{slug}", status_code=202)
async def close_project(slug: str, body: CloseRequest, admin: Admin, db: Db, service: Closer) -> Closing:
    project = await ProjectRepository(db).active_by_slug(slug)
    if project is None:
        raise NotFound()
    row = await PeopleRepository(db).by_username(admin.username)
    return await close(service, project, body, Actor("admin", row.id if row else None), "admin")


@router.delete("/projects/{slug}/members/{username}", status_code=204)
async def remove_member(slug: str, username: str, admin: Admin, service: Membership) -> None:
    """Not the last member (the project is closed instead), nor someone with a session in it."""
    await service.remove_member(admin, slug, username)


def admin_clients(db: Db, secrets: Annotated[KeyStore, Depends(get_client_secrets)]) -> AdminClients:
    return AdminClients(ClientRepository(db), PeopleRepository(db), AuditService(db), secrets)


Clients = Annotated[AdminClients, Depends(admin_clients)]


def _client(row) -> ClientView:
    return ClientView(
        id=row.id,
        authentik_client_id=row.authentik_client_id,
        authentik_application=row.authentik_application,
        name=row.name,
        slurm_account=row.slurm_account,
        client_class=row.client_class,
        weekly_hours=float(row.weekly_hours) if row.weekly_hours is not None else None,
        max_reservation_cpus=row.max_reservation_cpus,
        llm_minutes_per_batch=row.llm_minutes_per_batch,
        callback_url=row.callback_url,
        state=row.state,
    )


@router.get("/clients")
async def clients(admin: Admin, service: Clients) -> list[ClientView]:
    return [_client(row) for row in await service.list()]


@router.post("/clients", status_code=201)
async def register_client(body: ClientCreate, admin: Admin, service: Clients) -> ClientRegistered:
    row, secret = await service.register(admin, body.model_dump())
    return ClientRegistered(**_client(row).model_dump(), callback_secret=secret)


@router.put("/clients/{client_id}")
async def change_client(
    client_id: uuid.UUID, body: ClientChange, admin: Admin, service: Clients
) -> ClientView:
    return _client(await service.change(admin, client_id, body.model_dump(exclude_unset=True)))


def service_images(db: Db) -> AdminServiceImages:
    return AdminServiceImages(db, AuditService(db))


Images = Annotated[AdminServiceImages, Depends(service_images)]


async def _admin_actor(db, admin) -> Actor:
    row = await PeopleRepository(db).by_username(admin.username)
    return Actor("admin", row.id if row else None)


def _option(row) -> ServiceImageView:
    return ServiceImageView(
        id=row.id,
        name=row.name,
        image_ref=row.image_ref,
        digest=row.digest,
        model=row.models[0] if row.models else None,
        health_route=row.health_route,
        preference=row.preference,
        gpus=row.gpus,
        cpus=row.cpus,
        max_minutes=row.max_minutes,
        idle_minutes=row.idle_minutes,
        created_at=row.created_at,
    )


@router.get("/clients/{client_id}/service-images")
async def client_service_images(client_id: uuid.UUID, admin: Admin, images: Images) -> list[ServiceImageView]:
    """The active options, by service and in the order they are tried."""
    return [_option(row) for row in await images.list(client_id)]


@router.post("/clients/{client_id}/service-images", status_code=201)
async def register_service_image(
    client_id: uuid.UUID, body: ServiceImageCreate, admin: Admin, db: Db, images: Images
) -> ServiceImageView:
    """A new option goes last in its service's order."""
    return _option(await images.register(await _admin_actor(db, admin), client_id, body.model_dump()))


@router.patch("/service-images/{image_id}")
async def change_service_image(
    image_id: uuid.UUID, body: ServiceImageChange, admin: Admin, db: Db, images: Images
) -> ServiceImageView:
    return _option(
        await images.change(await _admin_actor(db, admin), image_id, body.model_dump(exclude_unset=True))
    )


@router.put("/clients/{client_id}/services/{name}/order", status_code=204)
async def order_service_images(
    client_id: uuid.UUID, name: str, body: ServiceOrder, admin: Admin, db: Db, images: Images
) -> None:
    await images.reorder(await _admin_actor(db, admin), client_id, name, body.ids)


@router.delete("/service-images/{image_id}", status_code=204)
async def retire_service_image(image_id: uuid.UUID, admin: Admin, db: Db, images: Images) -> None:
    """Retired, the image can no longer be opened; sessions running keep it until they end."""
    await images.retire(await _admin_actor(db, admin), image_id)


def service_sessions(
    db: Db,
    slurm: Annotated[Slurm, Depends(get_slurm)],
    relay: Annotated[ServiceRelay, Depends(get_service_relay)],
) -> ServiceSessions:
    return ServiceSessions(db, slurm, relay, AuditService(db), get_settings().SERVICE_SLURM_USER)


@router.post("/service-sessions/{session_id}/end", status_code=204)
async def end_service_session(
    session_id: uuid.UUID,
    admin: Admin,
    db: Db,
    sessions: Annotated[ServiceSessions, Depends(service_sessions)],
) -> None:
    """The job is cancelled and the service is told the admin ended it."""
    await sessions.end_by_admin(await _admin_actor(db, admin), session_id)


def admin_batches(
    db: Db,
    slurm: Annotated[Slurm, Depends(get_slurm)],
    files: Annotated[BatchFiles, Depends(get_batch_files)],
) -> LlmBatches:
    settings = get_settings()
    return LlmBatches(db, slurm, files, AuditService(db), settings.LLM_SLURM_USER, settings.LLM_CPUS)


Batches = Annotated[LlmBatches, Depends(admin_batches)]


def history_service(db: Db) -> HistoryService:
    return HistoryService(HistoryRepository(db), ServiceSessionRepository(db))


@router.get("/history")
async def history(
    admin: Admin,
    service: Annotated[HistoryService, Depends(history_service)],
    kind: Annotated[Kind, Query()] = "all",
    since: Annotated[AwareDatetime | None, Query(alias="from")] = None,
    until: Annotated[AwareDatetime | None, Query(alias="to")] = None,
) -> list[HistoryEntry]:
    """What people and services ran, newest first (sessions that ended, AI batches, reservations)."""
    return await service.entries(kind, since, until)


@router.get("/llm/batches")
async def llm_batches(admin: Admin, service: Batches) -> list[AdminBatch]:
    """Newest first, with the service's name; never the items or the answers."""
    return [
        AdminBatch(
            id=batch.id,
            service=name,
            state=batch.state,
            items_total=batch.items_total,
            items_done=batch.items_done,
            max_ai_minutes=batch.max_ai_minutes,
            ai_seconds_used=batch.ai_seconds_used,
            preemptions=batch.preemptions,
            created_at=batch.created_at,
            finished_at=batch.finished_at,
        )
        for batch, name in await service.recent()
    ]


@router.post("/llm/batches/{batch_id}/cancel", status_code=204)
async def cancel_batch(batch_id: uuid.UUID, admin: Admin, db: Db, service: Batches) -> None:
    row = await PeopleRepository(db).by_username(admin.username)
    await service.cancel(Actor("admin", row.id if row else None), batch_id)
