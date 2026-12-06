import uuid
from datetime import datetime, timedelta
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field, computed_field, model_validator

Ide = Literal["rstudio", "jupyter", "vscode", "terminal"]
Runtime = Literal["r", "python", "node"]

# Durations move in quarters of an hour: the portal types hh:mm, and hours keep two exact decimals.
DURATION_STEP = timedelta(minutes=15)
MAX_DURATION = timedelta(hours=48)


def hours_of(duration: timedelta) -> float:
    if duration <= timedelta(0) or duration > MAX_DURATION:
        raise ValueError("duration must be more than 0 and at most 48 hours")
    if duration % DURATION_STEP:
        raise ValueError("duration must be a multiple of 15 minutes")
    return duration / timedelta(hours=1)


class _Duration(BaseModel):
    """How long: `duration` in ISO 8601 (PT3H30M), or `hours` as a number, which the portal sent
    before and which stays for one version (docs/plano/UX-SERVIDOR.md in INFRA, 3.1). Exactly
    one; `hours` holds the value either way."""

    duration: timedelta | None = None
    hours: float | None = Field(default=None, gt=0, le=48)

    @model_validator(mode="after")
    def one_of(self):
        if (self.duration is None) == (self.hours is None):
            raise ValueError("send duration (ISO 8601) or hours, not both")
        if self.duration is not None:
            self.hours = hours_of(self.duration)
        return self


class SessionRequest(_Duration):
    project: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")
    ide: Ide
    cpus: int = Field(gt=0, le=256)
    # People's sessions get no GPU yet (only service sessions do): anything but 0 is refused.
    gpus: int = Field(default=0, ge=0, le=8)
    mode: Literal["asap", "scheduled"] = "asap"
    # RFC 3339 with its offset: a time without one would be read in the server's zone.
    start: AwareDatetime | None = None
    packages: dict[Runtime, list[str]] | None = None
    # The admin decides whether a project may reach the internet; the person decides, session by
    # session, whether this one does. Off unless asked.
    internet: bool = False


class ExtendRequest(_Duration):
    pass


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
    # ends_at is when the session is due to end; ended_at when it did (an early end, an idle one),
    # which the history needs for the time really used.
    ends_at: datetime | None
    ended_at: datetime | None = None
    open_url: str | None
    idle: Idle | None = None
    usage: Usage | None = None
    oversized: bool | None = None

    @computed_field
    @property
    def duration(self) -> timedelta:
        """The same as `hours`, in ISO 8601 (PT3H30M)."""
        return timedelta(hours=self.hours)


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
