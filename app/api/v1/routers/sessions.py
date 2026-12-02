import uuid
from datetime import datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import AwareDatetime, ValidationError

from app.api.v1.dependencies import CurrentPerson, Db, require_member
from app.api.v1.integrations import get_hub, get_mailer, get_prep_status, get_slurm
from app.core.errors import InvalidRequest
from app.domain.schemas.sessions import (
    AsapEstimate,
    Availability,
    AvailabilityWindow,
    ExtendRequest,
    ResizeRequest,
    Session,
    SessionList,
    SessionRequest,
)
from app.integrations.jupyterhub.port import Hub
from app.integrations.mail.port import Mailer
from app.integrations.prep_status import PrepStatus
from app.integrations.slurm.port import Slurm
from app.repositories.sessions import SessionRepository
from app.repositories.settings import SettingsRepository
from app.services.availability import AvailabilityService
from app.services.sessions import SessionService, build_session_service

router = APIRouter(prefix="/v1/sessions", tags=["sessions"])


def service(
    db: Db,
    hub: Annotated[Hub, Depends(get_hub)],
    slurm: Annotated[Slurm, Depends(get_slurm)],
    prep: Annotated[PrepStatus, Depends(get_prep_status)],
    mailer: Annotated[Mailer, Depends(get_mailer)],
) -> SessionService:
    return build_session_service(db, hub, slurm, prep, mailer)


Sessions = Annotated[SessionService, Depends(service)]


async def _view(sessions: SessionService, session, project, owner) -> Session:
    status = await sessions.hub.server(owner.username, project.slug)
    rules = await sessions.idle_rules()
    return sessions.view(session, project, owner, status.url if status else None, rules)


@router.post("", status_code=201)
async def request_session(body: SessionRequest, person: CurrentPerson, db: Db, sessions: Sessions) -> Session:
    project = await require_member(body.project, person, db)
    session = await sessions.request(person, project, body)
    await db.commit()
    session, project, owner = await sessions.sessions.get(session.id)
    return await _view(sessions, session, project, owner)


@router.get("")
async def list_sessions(
    person: CurrentPerson,
    sessions: Sessions,
    state: Annotated[Literal["active", "past"], Query()] = "active",
    project: Annotated[str | None, Query(pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")] = None,
    since: Annotated[AwareDatetime | None, Query(alias="from")] = None,
    until: Annotated[AwareDatetime | None, Query(alias="to")] = None,
) -> SessionList:
    """The person's projects' sessions; `project`, `from` and `to` narrow the history."""
    slugs = person.project_slugs & {project} if project else person.project_slugs
    rows = await sessions.sessions.for_projects(slugs, live=state == "active", since=since, until=until)
    return SessionList(items=[sessions.view(s, p, o, None) for s, p, o in rows])


def availability_service(db: Db, slurm: Annotated[Slurm, Depends(get_slurm)]) -> AvailabilityService:
    return AvailabilityService(slurm, SessionRepository(db), SettingsRepository(db))


@router.get("/availability")
async def availability(
    person: CurrentPerson,
    db: Db,
    finder: Annotated[AvailabilityService, Depends(availability_service)],
    project: Annotated[str, Query(pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")],
    cpus: Annotated[int, Query(gt=0, le=256)],
    duration: Annotated[timedelta | None, Query()] = None,
    hours: Annotated[float | None, Query(gt=0, le=48)] = None,
    start: Annotated[datetime | None, Query(alias="from")] = None,
    days: Annotated[int, Query(gt=0, le=60)] = 7,
) -> Availability:
    try:
        wanted = ExtendRequest(duration=duration, hours=hours).hours
    except ValidationError:
        raise InvalidRequest("duration: send duration (ISO 8601, quarters of an hour) or hours") from None
    row = await require_member(project, person, db)
    found = await finder.find(row, cpus, wanted, start, days)
    return Availability(
        asap=AsapEstimate(expected_start=found.asap.expected_start, reason=found.asap.reason),
        windows=[AvailabilityWindow(start=w.start, end=w.end) for w in found.windows],
        slot_minutes=found.slot_minutes,
    )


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


@router.post("/{session_id}/extend")
async def extend_session(
    session_id: uuid.UUID, body: ExtendRequest, person: CurrentPerson, db: Db, sessions: Sessions
) -> Session:
    session, project, owner = await sessions.get_visible(person, session_id)
    await sessions.extend(person, session, project, owner, body.hours)
    session, project, owner = await sessions.sessions.get(session_id)
    return await _view(sessions, session, project, owner)


@router.post("/{session_id}/resize")
async def resize_session(
    session_id: uuid.UUID, body: ResizeRequest, person: CurrentPerson, db: Db, sessions: Sessions
) -> Session:
    session, project, owner = await sessions.get_visible(person, session_id)
    await sessions.resize(person, session, project, owner, body.cpus)
    await db.commit()
    return await _view(sessions, session, project, owner)
