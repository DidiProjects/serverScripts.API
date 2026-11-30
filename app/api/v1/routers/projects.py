from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.api.v1.dependencies import CurrentPerson, Db, MemberProject
from app.api.v1.integrations import get_key_store, get_mailer, get_storage_gateway
from app.core.errors import InvalidRequest
from app.domain.schemas.projects import Disk, Member, ProjectDetail
from app.integrations.mail.port import Mailer
from app.integrations.openbao.client import KeyStore
from app.integrations.storage_gateway.port import StorageGateway
from app.repositories.people import PeopleRepository
from app.repositories.projects import ProjectRepository
from app.services.audit import Actor, AuditService
from app.services.notifications import Notifier
from app.services.project_close import ProjectClosing

router = APIRouter(prefix="/v1/projects", tags=["projects"])


@router.get("/{slug}")
async def project(project: MemberProject, db: Db) -> ProjectDetail:
    members = await ProjectRepository(db).members(project.id)
    return ProjectDetail(
        slug=project.slug,
        name=project.name,
        kind=project.kind,
        members=[Member(username=m.username, display_name=m.display_name) for m in members],
        disk=Disk(used=project.used_bytes, quota=project.quota_bytes),
        last_used_at=project.last_used_at,
        expires_at=project.expires_at,
        project_class=project.project_class,
    )


class CloseRequest(BaseModel):
    confirm: str


class Closing(BaseModel):
    slug: str
    state: str


def closing_service(
    db: Db,
    gateway: Annotated[StorageGateway, Depends(get_storage_gateway)],
    keys: Annotated[KeyStore, Depends(get_key_store)],
    mailer: Annotated[Mailer, Depends(get_mailer)],
) -> ProjectClosing:
    return ProjectClosing(ProjectRepository(db), AuditService(db), gateway, keys, Notifier(db, mailer))


Closer = Annotated[ProjectClosing, Depends(closing_service)]


async def close(service: ProjectClosing, project, body: CloseRequest, actor: Actor, reason) -> Closing:
    if body.confirm != project.slug:
        raise InvalidRequest("Confirme com o identificador do projeto.", fields={"confirm": "mismatch"})
    project_id, slug = project.id, project.slug
    await service.start(project, actor, reason)
    closed = await service.finish(project_id)
    return Closing(slug=slug, state="closed" if closed else "closing")


@router.delete("/{slug}", status_code=202)
async def close_project(
    body: CloseRequest, project: MemberProject, person: CurrentPerson, db: Db, service: Closer
) -> Closing:
    """Any member (projects have no owner). Files and key are destroyed; 202 while that finishes."""
    row = await PeopleRepository(db).by_username(person.username)
    return await close(service, project, body, Actor("person", row.id if row else None), "member")
