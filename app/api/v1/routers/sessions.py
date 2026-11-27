import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query

from app.api.v1.dependencies import CurrentPerson, Db, require_member
from app.api.v1.integrations import get_hub, get_prep_status, get_slurm
from app.domain.schemas.sessions import Session, SessionList, SessionRequest
from app.integrations.jupyterhub.port import Hub
from app.integrations.prep_status import PrepStatus
from app.integrations.slurm.port import Slurm
from app.services.sessions import SessionService, build_session_service

router = APIRouter(prefix="/v1/sessions", tags=["sessions"])


def service(
    db: Db,
    hub: Annotated[Hub, Depends(get_hub)],
    slurm: Annotated[Slurm, Depends(get_slurm)],
    prep: Annotated[PrepStatus, Depends(get_prep_status)],
) -> SessionService:
    return build_session_service(db, hub, slurm, prep)


Sessions = Annotated[SessionService, Depends(service)]


async def _view(sessions: SessionService, session, project, owner) -> Session:
    status = await sessions.hub.server(owner.username, project.slug)
    return sessions.view(session, project, owner, status.url if status else None)


@router.post("", status_code=201)
async def request_session(body: SessionRequest, person: CurrentPerson, db: Db, sessions: Sessions) -> Session:
    project = await require_member(body.project, person, db)
    session = await sessions.request(person, project, body)
    await db.commit()
    session, project, owner = await sessions.sessions.get(session.id)
    return await _view(sessions, session, project, owner)


@router.get("")
async def list_sessions(
    person: CurrentPerson, sessions: Sessions, state: Annotated[Literal["active", "past"], Query()] = "active"
) -> SessionList:
    rows = await sessions.sessions.for_projects(person.project_slugs, live=state == "active")
    return SessionList(items=[sessions.view(s, p, o, None) for s, p, o in rows])


@router.get("/{session_id}")
async def get_session(session_id: uuid.UUID, person: CurrentPerson, db: Db, sessions: Sessions) -> Session:
    session, project, owner = await sessions.get_visible(person, session_id)
    await sessions.refresh(session, project, owner)
    await db.commit()
    return await _view(sessions, session, project, owner)


@router.post("/{session_id}/end")
async def end_session(session_id: uuid.UUID, person: CurrentPerson, db: Db, sessions: Sessions) -> Session:
    session, project, owner = await sessions.get_visible(person, session_id)
    await sessions.end(person, session, project, owner)
    await db.commit()
    return sessions.view(session, project, owner, None)
