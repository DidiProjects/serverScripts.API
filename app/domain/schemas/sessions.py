import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

Ide = Literal["rstudio", "jupyter", "vscode"]
Runtime = Literal["r", "python", "node"]


class SessionRequest(BaseModel):
    project: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")
    ide: Ide
    cpus: int = Field(gt=0, le=256)
    hours: float = Field(gt=0, le=48)
    mode: Literal["asap", "scheduled"] = "asap"
    start: datetime | None = None
    packages: dict[Runtime, list[str]] | None = None


class ExtendRequest(BaseModel):
    hours: float = Field(gt=0, le=48)


class ResizeRequest(BaseModel):
    cpus: int = Field(gt=0, le=256)


class ProjectRef(BaseModel):
    slug: str
    name: str


class Queue(BaseModel):
    expected_start: datetime | None
    reason: str | None = None


class FailedPackage(BaseModel):
    runtime: str
    package: str
    reason: str


class Preparation(BaseModel):
    state: Literal["running", "done", "partial", "failed"]
    total: int | None = None
    installed: int | None = None
    failed: list[FailedPackage]


class Usage(BaseModel):
    max_memory_mb: int
    avg_cpus: float


class Idle(BaseModel):
    minutes: int
    warn_at: int
    end_at: int


class Session(BaseModel):
    id: uuid.UUID
    project: ProjectRef
    owner: str
    ide: Ide
    cpus: int
    memory_mb: int
    hours: float
    internet: bool
    mode: str
    state: str
    end_reason: str | None
    queue: Queue | None
    preparation: Preparation | None = None
    starts_at: datetime | None
    ends_at: datetime | None
    open_url: str | None
    idle: Idle | None = None
    usage: Usage | None = None
    oversized: bool | None = None


class SessionList(BaseModel):
    items: list[Session]
    next_cursor: str | None = None


class AvailabilityWindow(BaseModel):
    start: datetime
    end: datetime  # exclusive: the last possible start is end - slot_minutes


class AsapEstimate(BaseModel):
    expected_start: datetime | None
    reason: Literal["free", "reservation", "busy", "locked"]


class Availability(BaseModel):
    asap: AsapEstimate
    windows: list[AvailabilityWindow]
    slot_minutes: int
