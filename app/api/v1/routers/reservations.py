"""/v1/reservations (roadmap 8.1): an external service's own reservations, with its client
credentials token."""

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import AwareDatetime, BaseModel, Field

from app.api.v1.dependencies import CurrentClient, Db
from app.api.v1.integrations import get_slurm
from app.core.config import get_settings
from app.integrations.slurm.port import Slurm
from app.repositories.clients import ClientRepository
from app.repositories.sessions import SessionRepository
from app.repositories.settings import SettingsRepository
from app.services.audit import AuditService
from app.services.reservations import Reservations

router = APIRouter(prefix="/v1/reservations", tags=["reservations"])


class ReservationRequest(BaseModel):
    start: AwareDatetime
    end: AwareDatetime
    cpus: int = Field(gt=0, le=256)


class Reservation(BaseModel):
    id: uuid.UUID
    start: datetime
    end: datetime
    cpus: int
    memory_mb: int
    state: str


def reservations_service(db: Db, slurm: Annotated[Slurm, Depends(get_slurm)]) -> Reservations:
    return Reservations(
        ClientRepository(db),
        SessionRepository(db),
        SettingsRepository(db),
        AuditService(db),
        slurm,
        get_settings().SESSION_MEMORY_MB_PER_CPU,
    )


Service = Annotated[Reservations, Depends(reservations_service)]


def view(row) -> Reservation:
    return Reservation(
        id=row.id,
        start=row.period.lower,
        end=row.period.upper,
        cpus=row.cpus,
        memory_mb=row.memory_mb,
        state=row.state,
    )


@router.get("")
async def mine(client: CurrentClient, service: Service) -> list[Reservation]:
    return [view(row) for row in await service.list(client)]


@router.post("", status_code=201)
async def book(body: ReservationRequest, client: CurrentClient, service: Service) -> Reservation:
    return view(await service.book(client, body.start, body.end, body.cpus))


@router.delete("/{reservation_id}", status_code=204)
async def cancel(reservation_id: uuid.UUID, client: CurrentClient, service: Service) -> None:
    await service.cancel(client, reservation_id)
