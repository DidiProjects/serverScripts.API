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


class ProjectRef(BaseModel):
    slug: str
    name: str


class Queue(BaseModel):
    expected_start: datetime | None
    reason: str | None = None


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
    preparation: None = None  # package preparation arrives in 3.5
    starts_at: datetime | None
    ends_at: datetime | None
    open_url: str | None
    idle: None = None  # inactivity arrives in 5.2


class SessionList(BaseModel):
    items: list[Session]
    next_cursor: str | None = None
