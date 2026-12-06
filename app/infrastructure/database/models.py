"""ORM mappings of the tables the migrations create (alembic/versions). The migrations are the
schema's source; these only read and write it."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, ClassVar

from sqlalchemy import BigInteger, DateTime, ForeignKey, Numeric, Text
from sqlalchemy.dialects.postgresql import ARRAY, INET, JSONB, TSTZRANGE, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    # Every timestamp of the schema is TIMESTAMPTZ.
    type_annotation_map: ClassVar = {datetime: DateTime(timezone=True)}


class PersonRow(Base):
    __tablename__ = "people"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default="gen_random_uuid()"
    )
    username: Mapped[str] = mapped_column(Text, unique=True)
    display_name: Mapped[str | None]
    email: Mapped[str | None]
    uid: Mapped[int] = mapped_column(unique=True)
    gid: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(server_default="now()")
    last_seen_at: Mapped[datetime | None]
    authentik_pk: Mapped[int | None] = mapped_column(unique=True)


class ProjectRow(Base):
    __tablename__ = "projects"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default="gen_random_uuid()"
    )
    # Unique among projects not closed (migration 0019): a closed project's name can come back.
    slug: Mapped[str] = mapped_column(Text)
    name: Mapped[str]
    kind: Mapped[str]
    gid: Mapped[int] = mapped_column(unique=True)
    project_class: Mapped[str] = mapped_column("class", server_default="normal")
    class_until: Mapped[datetime | None]
    quota_bytes: Mapped[int] = mapped_column(BigInteger)
    internet_access: Mapped[bool] = mapped_column(server_default="false")
    used_bytes: Mapped[int] = mapped_column(BigInteger, server_default="0")
    storage_ready_at: Mapped[datetime | None]
    last_used_at: Mapped[datetime] = mapped_column(server_default="now()")
    expires_at: Mapped[datetime]
    retention_warned_at: Mapped[datetime | None]
    state: Mapped[str] = mapped_column(server_default="active")
    created_at: Mapped[datetime] = mapped_column(server_default="now()")
    closed_at: Mapped[datetime | None]
    closed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    close_reason: Mapped[str | None]
    # The mirror group exec-proj-<slug> the API keeps in authentik for the node's sssd.
    authentik_group: Mapped[str | None]


class ProjectMemberRow(Base):
    __tablename__ = "project_members"

    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id"), primary_key=True)
    person_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("people.id"), primary_key=True)
    synced_at: Mapped[datetime] = mapped_column(server_default="now()")


class ProjectInvitationRow(Base):
    """To an e-mail (a link: only the token's sha256 is kept, shown once to whoever invited) or to a
    username (answered in the platform, no link)."""

    __tablename__ = "project_invitations"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default="gen_random_uuid()"
    )
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id"))
    email: Mapped[str | None]
    username: Mapped[str | None]
    token_hash: Mapped[str | None] = mapped_column(unique=True)
    invited_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    created_at: Mapped[datetime] = mapped_column(server_default="now()")
    expires_at: Mapped[datetime]
    accepted_at: Mapped[datetime | None]
    accepted_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    revoked_at: Mapped[datetime | None]
    declined_at: Mapped[datetime | None]


class AdminSettingRow(Base):
    __tablename__ = "admin_settings"

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[Any] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(server_default="now()")
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))


class AuditEventRow(Base):
    """Insert only: the app's role has no UPDATE or DELETE here (migration 0001)."""

    __tablename__ = "audit_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    at: Mapped[datetime] = mapped_column(server_default="now()")
    actor_kind: Mapped[str]
    actor_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    action: Mapped[str]
    project_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    target_kind: Mapped[str | None]
    target_ref: Mapped[str | None]
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    details: Mapped[Any | None] = mapped_column(JSONB)
    ip: Mapped[str | None] = mapped_column(INET)


class SessionRow(Base):
    __tablename__ = "sessions"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default="gen_random_uuid()"
    )
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id"))
    person_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("people.id"))
    ide: Mapped[str]
    cpus: Mapped[int]
    memory_mb: Mapped[int]
    hours: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    mode: Mapped[str]
    internet: Mapped[bool] = mapped_column(server_default="false")
    state: Mapped[str]
    period: Mapped[Any] = mapped_column(TSTZRANGE)
    expected_start: Mapped[datetime | None]
    estimate_baseline: Mapped[datetime | None]
    end_warned: Mapped[int | None]
    started_at: Mapped[datetime | None]
    ends_at: Mapped[datetime | None]
    ended_at: Mapped[datetime | None]
    end_reason: Mapped[str | None]
    slurm_job_id: Mapped[int | None] = mapped_column(BigInteger)
    slurm_reservation: Mapped[str | None]
    hub_server: Mapped[str | None]
    packages: Mapped[Any] = mapped_column(JSONB)
    prep_job_id: Mapped[int | None] = mapped_column(BigInteger)
    prep_state: Mapped[str | None]
    prep_failed: Mapped[Any | None] = mapped_column(JSONB)
    idle_minutes: Mapped[int] = mapped_column(server_default="0")
    idle_warned_at: Mapped[datetime | None]
    cpu_seconds: Mapped[float | None]
    cpu_sampled_at: Mapped[datetime | None]
    usage_max_mem_mb: Mapped[int | None]
    usage_avg_cpus: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    created_at: Mapped[datetime] = mapped_column(server_default="now()")


class PackageListRow(Base):
    __tablename__ = "package_lists"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default="gen_random_uuid()"
    )
    project_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("projects.id"))
    runtime: Mapped[str]
    packages: Mapped[Any] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(server_default="now()")
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))


class UploadRow(Base):
    """An upload in progress; no file name (the gateway keeps the destination in the project)."""

    __tablename__ = "uploads"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id"))
    person_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("people.id"))
    length: Mapped[int] = mapped_column(BigInteger)
    path_hash: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default="now()")
    expires_at: Mapped[datetime]


class ClientRow(Base):
    __tablename__ = "clients"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default="gen_random_uuid()"
    )
    authentik_client_id: Mapped[str] = mapped_column(Text, unique=True)
    authentik_application: Mapped[str | None]
    name: Mapped[str]
    slurm_account: Mapped[str]
    client_class: Mapped[str] = mapped_column("class", server_default="normal")
    weekly_hours: Mapped[Decimal | None] = mapped_column(Numeric(5, 1))
    max_reservation_cpus: Mapped[int | None]
    llm_minutes_per_batch: Mapped[int | None]
    callback_url: Mapped[str | None]
    callback_secret_ref: Mapped[str | None]
    state: Mapped[str] = mapped_column(server_default="active")


class ReservationRow(Base):
    __tablename__ = "reservations"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default="gen_random_uuid()"
    )
    client_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("clients.id"))
    kind: Mapped[str]
    period: Mapped[Any] = mapped_column(TSTZRANGE)
    cpus: Mapped[int]
    memory_mb: Mapped[int]
    slurm_reservation: Mapped[str]
    state: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default="now()")


class LlmBatchRow(Base):
    __tablename__ = "llm_batches"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default="gen_random_uuid()"
    )
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("clients.id"))
    state: Mapped[str]
    items_total: Mapped[int]
    items_done: Mapped[int] = mapped_column(server_default="0")
    max_ai_minutes: Mapped[int]
    ai_seconds_used: Mapped[int] = mapped_column(server_default="0")
    preemptions: Mapped[int] = mapped_column(server_default="0")
    slurm_job_id: Mapped[int | None] = mapped_column(BigInteger)
    run_started_at: Mapped[datetime | None]
    callback_url: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default="now()")
    finished_at: Mapped[datetime | None]


class ServiceImageRow(Base):
    __tablename__ = "service_images"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default="gen_random_uuid()"
    )
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("clients.id"))
    name: Mapped[str]
    image_ref: Mapped[str]
    digest: Mapped[str]
    models: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default="{}")
    health_route: Mapped[str] = mapped_column(server_default="/health")
    preference: Mapped[int] = mapped_column(server_default="1")
    gpus: Mapped[int] = mapped_column(server_default="0")
    cpus: Mapped[int]
    max_minutes: Mapped[int]
    idle_minutes: Mapped[int]
    state: Mapped[str] = mapped_column(server_default="active")
    created_at: Mapped[datetime] = mapped_column(server_default="now()")


class ServiceSessionRow(Base):
    __tablename__ = "service_sessions"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default="gen_random_uuid()"
    )
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("clients.id"))
    image_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("service_images.id"))
    state: Mapped[str]
    end_reason: Mapped[str | None]
    gpus: Mapped[int] = mapped_column(server_default="0")
    cpus: Mapped[int]
    minutes: Mapped[int]
    port: Mapped[int]
    slurm_job_id: Mapped[int | None] = mapped_column(BigInteger)
    expected_start_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default="now()")
    started_at: Mapped[datetime | None]
    ready_at: Mapped[datetime | None]
    last_activity_at: Mapped[datetime | None]
    ended_at: Mapped[datetime | None]
