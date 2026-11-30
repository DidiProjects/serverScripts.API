"""/v1/admin/* answers: metadata only, never a file's name, path or content (CLAUDE.md;
tests/security/test_admin_schemas.py walks them)."""

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

JobClass = Literal["alta", "normal", "fundo"]


class ClassUse(BaseModel):
    job_class: str
    cpus: int
    jobs: int


class Hold(BaseModel):
    start: datetime
    end: datetime
    cpus: int


class Server(BaseModel):
    paused: bool
    cpus_total: int
    cpus_used: int
    by_class: list[ClassUse]
    reservations_today: list[Hold]
    sessions_by_state: dict[str, int]


class QueueEntry(BaseModel):
    session_id: uuid.UUID
    person: str
    project: str
    job_class: str | None
    ide: str
    cpus: int
    memory_mb: int
    state: str
    mode: str
    expected_start: datetime | None
    ends_at: datetime | None
    slurm_job_id: int | None


class AdminQueue(BaseModel):
    sessions: list[QueueEntry]
    reservations: list[Hold]


class AdminExtend(BaseModel):
    hours: float = Field(gt=0, le=48)


class ClassChange(BaseModel):
    job_class: JobClass


class ClassLimit(BaseModel):
    job_class: str
    priority: int
    max_cpus: int | None


class ClassesChange(BaseModel):
    limits: dict[JobClass, int | None]

    @field_validator("limits")
    @classmethod
    def positive(cls, limits):
        if any(cpus is not None and not 1 <= cpus <= 256 for cpus in limits.values()):
            raise ValueError("max_cpus between 1 and 256, or null")
        return limits


class SettingsView(BaseModel):
    settings: dict[str, Any]
