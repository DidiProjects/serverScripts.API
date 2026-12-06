"""/v1/services (INFRA plan 5.10, roadmap 9): a registered service's sessions from its own image,
with its client credentials. The service talks to its session only through /http/, relayed by
this API to the node and the port it chose."""

import uuid
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.v1.dependencies import CurrentClient, Db
from app.api.v1.integrations import get_service_relay, get_slurm
from app.core.config import get_settings
from app.core.errors import InvalidRequest
from app.infrastructure.database.session import get_session_factory
from app.integrations.service_relay import ServiceRelay
from app.integrations.slurm.port import Slurm
from app.services.audit import Actor, AuditService
from app.services.service_sessions import ServiceSessions

router = APIRouter(prefix="/v1/services", tags=["services"])
# A request to a model is a prompt, not a file: anything larger is refused before it is read.
MAX_BODY = 16 * 1024 * 1024
METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"]


class OpenRequest(BaseModel):
    image: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")
    digest: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    cpus: int = Field(gt=0, le=256)
    minutes: int = Field(gt=0, le=720)


class ServiceSession(BaseModel):
    id: uuid.UUID
    image: str
    digest: str
    state: str
    end_reason: str | None
    cpus: int
    minutes: int
    created_at: datetime
    started_at: datetime | None
    ready_at: datetime | None
    ended_at: datetime | None


def sessions_service(
    db: Db,
    slurm: Annotated[Slurm, Depends(get_slurm)],
    relay: Annotated[ServiceRelay, Depends(get_service_relay)],
) -> ServiceSessions:
    return ServiceSessions(db, slurm, relay, AuditService(db), get_settings().SERVICE_SLURM_USER)


Service = Annotated[ServiceSessions, Depends(sessions_service)]
Sessions = Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)]


def view(found) -> ServiceSession:
    session, image = found
    return ServiceSession(
        id=session.id,
        image=image.name,
        digest=image.digest,
        state=session.state,
        end_reason=session.end_reason,
        cpus=session.cpus,
        minutes=session.minutes,
        created_at=session.created_at,
        started_at=session.started_at,
        ready_at=session.ready_at,
        ended_at=session.ended_at,
    )


@router.post("", status_code=201)
async def open_session(body: OpenRequest, client: CurrentClient, service: Service) -> ServiceSession:
    return view(await service.open(client, body.image, body.digest, body.cpus, body.minutes))


@router.get("/{session_id}")
async def session(session_id: uuid.UUID, client: CurrentClient, service: Service) -> ServiceSession:
    return view(await service.get(client, session_id))


@router.delete("/{session_id}", status_code=204)
async def end_session(session_id: uuid.UUID, client: CurrentClient, service: Service) -> None:
    await service.end(Actor("client", client.id), client, session_id)


async def relay(
    session_id: uuid.UUID,
    path: str,
    request: Request,
    client: CurrentClient,
    service: Service,
    sessions: Sessions,
) -> StreamingResponse:
    declared = request.headers.get("content-length")
    if declared and (not declared.isdigit() or int(declared) > MAX_BODY):
        raise InvalidRequest("Corpo grande demais para uma sessão de serviço.", fields={"body": "too_large"})
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY:
            raise InvalidRequest(
                "Corpo grande demais para uma sessão de serviço.", fields={"body": "too_large"}
            )
    reply = await service.forward(
        client,
        session_id,
        request.method,
        "/" + path,
        request.url.query,
        list(request.headers.items()),
        body,
    )

    async def stream() -> AsyncIterator[bytes]:
        try:
            async for chunk in reply.body:
                yield chunk
        finally:
            await reply.close()
            # A long reply is activity until its last byte; the request's own session is gone.
            async with sessions() as db:
                await ServiceSessions(
                    db, service.slurm, service.relay, AuditService(db), service.slurm_user
                ).touch(session_id)
                await db.commit()

    return StreamingResponse(stream(), status_code=reply.status, headers=dict(reply.headers))


# One route per method: OpenAPI names each operation by its first method.
for _method in METHODS:
    router.add_api_route(
        "/{session_id}/http/{path:path}", relay, methods=[_method], name=f"relay_{_method.lower()}"
    )
