"""POST /internal/projects/{slug}/key: an encrypted project's key, for the node's Prolog (INFRA
images/slurm/project-key.py, roadmap 4.2). Signed like every internal route, and answered only
for a job that is a live session or preparation of that very project, so the node can never ask
for a project none of its jobs belongs to. Each answer is audited (the platform; which job)."""

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import or_, select, update

from app.api.v1.dependencies import Db
from app.api.v1.integrations import get_hub, get_key_store
from app.api.v1.internal.signature import InternalCaller
from app.core.errors import NotFound
from app.infrastructure.database.models import PersonRow, ProjectRow, SessionRow
from app.integrations.jupyterhub.port import Hub
from app.integrations.openbao.client import KeyStore
from app.services.audit import Actor, AuditService

router = APIRouter(prefix="/internal/projects", tags=["internal"], include_in_schema=False)

# A session's job runs from queued (the hub submitted it) to ending; a preparation's while preparing.
_LIVE = ("preparing", "queued", "starting", "ready", "ending")


class KeyRequest(BaseModel):
    job_id: int = Field(gt=0)


class KeyReply(BaseModel):
    key: str


async def _session_of(db, hub: Hub, slug: str, job_id: int) -> SessionRow | None:
    live = (
        select(SessionRow)
        .join(ProjectRow, ProjectRow.id == SessionRow.project_id)
        .where(ProjectRow.slug == slug, ProjectRow.state == "active", SessionRow.state.in_(_LIVE))
    )
    known = await db.scalar(
        live.where(or_(SessionRow.slurm_job_id == job_id, SessionRow.prep_job_id == job_id))
    )
    if known is not None:
        return known
    # The Prolog may run before the API learned the job id from the hub: ask the hub now.
    rows = await db.execute(
        live.add_columns(PersonRow.username)
        .join(PersonRow, PersonRow.id == SessionRow.person_id)
        .where(SessionRow.slurm_job_id.is_(None), SessionRow.state.in_(("queued", "starting")))
    )
    for session, username in rows.tuples().all():
        status = await hub.server(username, slug)
        if status is not None and status.job_id == job_id:
            await db.execute(
                update(SessionRow).where(SessionRow.id == session.id).values(slurm_job_id=job_id)
            )
            return session
    return None


@router.post("/{slug}/key")
async def project_key(
    slug: str,
    body: KeyRequest,
    caller: InternalCaller,
    db: Db,
    keys: Annotated[KeyStore, Depends(get_key_store)],
    hub: Annotated[Hub, Depends(get_hub)],
) -> KeyReply:
    session = await _session_of(db, hub, slug, body.job_id)
    if session is None:
        raise NotFound()
    key = await keys.get(slug)
    if key is None:
        raise NotFound()
    await AuditService(db).record(
        Actor("platform"),
        "project.key_released",
        project_id=session.project_id,
        target_kind="session",
        target_ref=str(session.id),
        details={"job_id": body.job_id},
    )
    await db.commit()
    return KeyReply(key=key)
