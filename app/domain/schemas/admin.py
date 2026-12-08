"""/v1/admin/* answers: metadata only, never a file's name, path or content (CLAUDE.md;
tests/security/test_admin_schemas.py walks them)."""

import uuid
from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from app.domain.schemas.sessions import ExtendRequest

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
    services_by_state: dict[str, int]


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


class ServiceQueueEntry(BaseModel):
    """A service session not ended: the service that asked, the option it got and its job."""

    id: uuid.UUID
    client: str
    service: str
    state: str
    gpus: int
    cpus: int
    minutes: int
    expected_start: datetime | None
    started_at: datetime | None
    ends_at: datetime | None
    slurm_job_id: int | None


class AdminQueue(BaseModel):
    sessions: list[QueueEntry]
    services: list[ServiceQueueEntry]
    reservations: list[Hold]


class AdminExtend(ExtendRequest):
    """`duration` (ISO 8601) or `hours`, as a person's extend."""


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


class NodeView(BaseModel):
    cpus: int
    memory_mb: int
    memory_mb_per_cpu: int


class SettingsView(BaseModel):
    settings: dict[str, Any]
    # What Slurm gives sessions; session.cpus.max cannot go above its cores.
    node: NodeView | None = None


class AdminMember(BaseModel):
    username: str
    display_name: str | None


class AdminProject(BaseModel):
    slug: str
    name: str
    kind: str
    members: int
    people: list[AdminMember] = []
    used_bytes: int
    quota_bytes: int
    project_class: str
    class_until: datetime | None
    internet_access: bool
    last_used_at: datetime
    expires_at: datetime
    storage_ready: bool


class ProjectChange(BaseModel):
    """Only what is given changes. `alta` needs the date it goes back to normal."""

    quota_bytes: int | None = Field(default=None, ge=1024**3, le=10 * 1024**4)
    project_class: Literal["alta", "normal"] | None = None
    class_until: datetime | None = None
    expires_at: datetime | None = None
    internet_access: bool | None = None


class IdeImage(BaseModel):
    ide: str
    image: str


class EgressRecord(BaseModel):
    id: int
    at: datetime
    session_id: uuid.UUID | None
    project: str | None
    person: str | None
    source: str
    destination: str
    method: str | None
    bytes_out: int
    bytes_in: int
    # git push: how many files changed, a count. Not "files": admin schemas carry no file fields.
    changes: int | None
    commits: int | None
    decision: str
    block_reason: str | None


class AuditRecord(BaseModel):
    id: int
    at: datetime
    actor_kind: str
    actor: str | None
    action: str
    project: str | None
    target_kind: str | None
    target_ref: str | None
    size_bytes: int | None
    details: dict[str, Any] | None


class ClientView(BaseModel):
    id: uuid.UUID
    authentik_client_id: str
    authentik_application: str | None
    name: str
    slurm_account: str
    client_class: str
    weekly_hours: float | None
    max_reservation_cpus: int | None
    llm_minutes_per_batch: int | None
    callback_url: str | None
    state: str


class ClientRegistered(ClientView):
    # Shown once: the service checks X-Signature of its webhooks with it.
    callback_secret: str


class ClientCreate(BaseModel):
    authentik_client_id: str = Field(min_length=1, max_length=200)
    # The slug of the service's application in authentik: its tokens' issuer.
    authentik_application: str = Field(pattern=r"^[A-Za-z0-9_-]{1,100}$")
    name: str = Field(min_length=1, max_length=120)
    slurm_account: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,39}$")
    client_class: Literal["normal", "fundo"] = "normal"
    weekly_hours: float | None = Field(default=None, gt=0, le=168)
    max_reservation_cpus: int | None = Field(default=None, gt=0, le=256)
    llm_minutes_per_batch: int | None = Field(default=None, gt=0, le=10_080)
    callback_url: str | None = Field(default=None, pattern=r"^https://[^\s]{4,500}$")


MODEL = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$"
IMAGE_REF = r"^ghcr\.io/didiprojects/[a-z0-9][a-z0-9._-]*@sha256:[0-9a-f]{64}$"
HEALTH_ROUTE = r"^/[A-Za-z0-9/._-]{0,200}$"


class ServiceImageCreate(BaseModel):
    """One option of a service a client may open as a session (INFRA plan 5.10): an image pinned by
    digest (the VM converts it with infra/service-image.sh), the model it serves and the resources
    it needs. A new option goes last in its service's order; one with no GPUs always fits."""

    name: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")
    image_ref: str = Field(pattern=IMAGE_REF)
    # A file in /srv/exec/models, bound at /models/<name> and told to the image as MODEL_FILE: a
    # plain name, never a way out of that folder.
    model: str | None = Field(default=None, pattern=MODEL)
    health_route: str = Field(default="/health", pattern=HEALTH_ROUTE)
    gpus: int = Field(default=0, ge=0, le=8)
    cpus: int = Field(gt=0, le=256)
    max_minutes: int = Field(gt=0, le=720)
    idle_minutes: int = Field(gt=0, le=720)


class ServiceImageChange(BaseModel):
    """Only what is sent changes; `model: null` takes the model away. Sessions already open keep
    the image and resources they started with."""

    image_ref: str | None = Field(default=None, pattern=IMAGE_REF)
    model: str | None = Field(default=None, pattern=MODEL)
    health_route: str | None = Field(default=None, pattern=HEALTH_ROUTE)
    gpus: int | None = Field(default=None, ge=0, le=8)
    cpus: int | None = Field(default=None, gt=0, le=256)
    max_minutes: int | None = Field(default=None, gt=0, le=720)
    idle_minutes: int | None = Field(default=None, gt=0, le=720)


class ServiceOrder(BaseModel):
    """Every active option of the service, by id, in the order they are tried."""

    ids: list[uuid.UUID] = Field(min_length=1, max_length=50)


class ServiceImageView(BaseModel):
    id: uuid.UUID
    name: str
    image_ref: str
    digest: str
    model: str | None
    health_route: str
    preference: int
    gpus: int
    cpus: int
    max_minutes: int
    idle_minutes: int
    created_at: datetime


class ClientChange(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    authentik_application: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,100}$")
    client_class: Literal["normal", "fundo"] | None = None
    weekly_hours: float | None = Field(default=None, gt=0, le=168)
    max_reservation_cpus: int | None = Field(default=None, gt=0, le=256)
    llm_minutes_per_batch: int | None = Field(default=None, gt=0, le=10_080)
    callback_url: str | None = Field(default=None, pattern=r"^https://[^\s]{4,500}$")
    state: Literal["active", "suspended"] | None = None


class AdminBatch(BaseModel):
    id: uuid.UUID
    service: str
    state: str
    items_total: int
    items_done: int
    max_ai_minutes: int
    ai_seconds_used: int
    preemptions: int
    created_at: datetime
    finished_at: datetime | None


class HistoryEntry(BaseModel):
    """One line of the admin's history: a person's session, or a service's session, AI batch or
    reservation. Metadata only. `id` is the session's, batch's or reservation's (a batch is
    cancelled by it)."""

    id: uuid.UUID
    at: datetime
    kind: Literal["person", "service"]
    who: str
    what: Literal["session", "service_session", "llm_batch", "reservation"]
    ide: str | None = None
    service: str | None = None
    gpus: int | None = None
    project: str | None = None
    cpus: int | None = None
    memory_mb: int | None = None
    duration: timedelta | None = None
    state: str
    end_reason: str | None = None
    items_total: int | None = None
    items_done: int | None = None
