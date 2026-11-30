"""POST /internal/egress/events (roadmap 6.5): egress-log (pkg-proxy, egress-proxy) and git-gateway
send what left the sessions, signed (docs/API.md, section 9)."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import AwareDatetime, BaseModel, Field

from app.api.v1.dependencies import Db
from app.api.v1.integrations import get_mailer
from app.api.v1.internal.signature import InternalCaller
from app.integrations.mail.port import Mailer
from app.repositories.egress import EgressRepository
from app.repositories.settings import SettingsRepository
from app.services.audit import AuditService
from app.services.egress import EgressService
from app.services.notifications import Notifier

# A host[:port], with at most two more parts (owner/repo): never a path inside a project.
DESTINATION = r"^[A-Za-z0-9.:\-]+(/[A-Za-z0-9._\-]+){0,2}$"

router = APIRouter(prefix="/internal/egress", tags=["internal"], include_in_schema=False)


class EgressEvent(BaseModel):
    at: AwareDatetime
    job_id: int | None = Field(default=None, gt=0)
    source: Literal["pkg", "proxy", "git"]
    destination: str = Field(
        min_length=1, max_length=255, pattern=r"^[A-Za-z0-9.:\-]+(/[A-Za-z0-9._\-]+){0,2}$"
    )
    method: str | None = Field(default=None, max_length=16)
    bytes_out: int = Field(default=0, ge=0)
    bytes_in: int = Field(default=0, ge=0)
    files: int | None = Field(default=None, ge=0)
    commits: int | None = Field(default=None, ge=0)
    decision: Literal["allowed", "blocked"]
    block_reason: str | None = Field(default=None, max_length=32)


class EgressBatch(BaseModel):
    events: list[EgressEvent] = Field(max_length=500)


def egress_service(db: Db, mailer: Annotated[Mailer, Depends(get_mailer)]) -> EgressService:
    return EgressService(EgressRepository(db), SettingsRepository(db), AuditService(db), Notifier(db, mailer))


@router.post("/events", status_code=202)
async def egress_events(
    batch: EgressBatch, caller: InternalCaller, service: Annotated[EgressService, Depends(egress_service)]
) -> dict[str, int]:
    return {"stored": await service.ingest([event.model_dump() for event in batch.events])}
