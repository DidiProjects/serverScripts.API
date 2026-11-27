"""POST /internal/slurm/events: slurmctld's PrologSlurmctld / EpilogSlurmctld (INFRA
images/slurm/job-event.sh) tell the API at once that a job started or ended. The event only
speeds things up: the session is refreshed from the hub and Slurm themselves, and the worker's
reconciliation reaches the same state without it (docs/ARQUITETURA.md, section 5)."""

from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.api.v1.dependencies import Db
from app.api.v1.internal.signature import InternalCaller
from app.api.v1.routers.sessions import Sessions

router = APIRouter(prefix="/internal/slurm", tags=["internal"], include_in_schema=False)


class JobEvent(BaseModel):
    job_id: int = Field(gt=0)
    event: Literal["start", "end"]
    state: str | None = None
    exit_code: str | None = Field(default=None, pattern=r"^\d+:\d+$")


@router.post("/events", status_code=202)
async def job_event(event: JobEvent, caller: InternalCaller, db: Db, sessions: Sessions) -> dict[str, bool]:
    found = await sessions.sessions.by_job(event.job_id)
    if found is None:
        # A session whose job id the API has not learned yet, or a job that is not a session's:
        # the reconciliation picks it up.
        return {"known": False}
    await sessions.refresh(*found)
    await db.commit()
    return {"known": True}
