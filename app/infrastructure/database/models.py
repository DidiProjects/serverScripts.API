"""ORM mappings of the tables the migrations create (alembic/versions). The migrations are the
schema's source; these only read and write it."""

import uuid
from datetime import datetime
from typing import Any, ClassVar

from sqlalchemy import BigInteger, DateTime, ForeignKey, Text
from sqlalchemy.dialects.postgresql import INET, JSONB, UUID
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


class ProjectRow(Base):
    __tablename__ = "projects"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default="gen_random_uuid()"
    )
    slug: Mapped[str] = mapped_column(Text, unique=True)
    name: Mapped[str]
    kind: Mapped[str]
    gid: Mapped[int] = mapped_column(unique=True)
    project_class: Mapped[str] = mapped_column("class", server_default="normal")
    class_until: Mapped[datetime | None]
    quota_bytes: Mapped[int] = mapped_column(BigInteger)
    internet_access: Mapped[bool] = mapped_column(server_default="false")
    used_bytes: Mapped[int] = mapped_column(BigInteger, server_default="0")
    last_used_at: Mapped[datetime] = mapped_column(server_default="now()")
    expires_at: Mapped[datetime]
    state: Mapped[str] = mapped_column(server_default="active")
    created_at: Mapped[datetime] = mapped_column(server_default="now()")
    closed_at: Mapped[datetime | None]
    closed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    close_reason: Mapped[str | None]


class ProjectMemberRow(Base):
    __tablename__ = "project_members"

    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id"), primary_key=True)
    person_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("people.id"), primary_key=True)
    synced_at: Mapped[datetime] = mapped_column(server_default="now()")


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
