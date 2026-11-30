"""/v1/llm/batches (roadmap 8.2): an external service's AI batches, with its client credentials."""

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, HttpUrl

from app.api.v1.dependencies import CurrentClient, Db
from app.api.v1.integrations import get_batch_files, get_slurm
from app.core.config import get_settings
from app.integrations.llm_files import BatchFiles
from app.integrations.slurm.port import Slurm
from app.services.audit import AuditService
from app.services.llm_batches import MAX_ITEMS, LlmBatches

router = APIRouter(prefix="/v1/llm", tags=["llm"])


class BatchItem(BaseModel):
    id: str = Field(min_length=1, max_length=100)
    prompt: str = Field(min_length=1, max_length=50_000)


class BatchRequest(BaseModel):
    items: list[BatchItem] = Field(min_length=1, max_length=MAX_ITEMS)
    max_ai_minutes: int = Field(default=30, gt=0, le=10_080)
    callback_url: HttpUrl | None = None


class Batch(BaseModel):
    id: uuid.UUID
    state: str
    items_total: int
    items_done: int
    max_ai_minutes: int
    ai_seconds_used: int
    preemptions: int
    created_at: datetime
    finished_at: datetime | None


class Answer(BaseModel):
    id: str
    response: str


class Results(BaseModel):
    items: list[Answer]


def batches_service(
    db: Db,
    slurm: Annotated[Slurm, Depends(get_slurm)],
    files: Annotated[BatchFiles, Depends(get_batch_files)],
) -> LlmBatches:
    settings = get_settings()
    return LlmBatches(db, slurm, files, AuditService(db), settings.LLM_SLURM_USER, settings.LLM_CPUS)


Service = Annotated[LlmBatches, Depends(batches_service)]


def view(row) -> Batch:
    return Batch(
        id=row.id,
        state=row.state,
        items_total=row.items_total,
        items_done=row.items_done,
        max_ai_minutes=row.max_ai_minutes,
        ai_seconds_used=row.ai_seconds_used,
        preemptions=row.preemptions,
        created_at=row.created_at,
        finished_at=row.finished_at,
    )


@router.post("/batches", status_code=201)
async def create(body: BatchRequest, client: CurrentClient, service: Service) -> Batch:
    items = [item.model_dump() for item in body.items]
    callback = str(body.callback_url) if body.callback_url else None
    return view(await service.create(client, items, body.max_ai_minutes, callback))


@router.get("/batches/{batch_id}")
async def batch(batch_id: uuid.UUID, client: CurrentClient, service: Service) -> Batch:
    return view(await service.get(client, batch_id))


@router.get("/batches/{batch_id}/results")
async def results(batch_id: uuid.UUID, client: CurrentClient, service: Service) -> Results:
    answers = await service.results(client, batch_id)
    return Results(items=[Answer(id=key, response=value) for key, value in answers.items()])
