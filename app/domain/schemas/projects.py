import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class Member(BaseModel):
    username: str
    display_name: str | None


class Disk(BaseModel):
    used: int
    quota: int


class Lock(BaseModel):
    """The session holding the project now (its exclusion constraint): whose, its state, until when."""

    session_id: uuid.UUID
    username: str
    by: str
    state: str
    until: datetime


class ProjectDetail(BaseModel):
    slug: str
    name: str
    kind: str
    members: list[Member]
    disk: Disk
    last_used_at: datetime
    expires_at: datetime
    project_class: str = Field(serialization_alias="class")
    # Whether its sessions reach the internet (through the egress proxy, each connection logged):
    # the session form says so before the person asks (TELAS 2, "Internet").
    internet: bool = False
    lock: Lock | None = None


class RepoLink(BaseModel):
    url: str = Field(max_length=200)
    mode: Literal["read", "read_write"] = "read_write"


class Repo(BaseModel):
    id: uuid.UUID
    url: str
    mode: str
    linked_by: str | None
    created_at: datetime


class ProjectCreate(BaseModel):
    name: str = Field(max_length=200)


class ProjectRef(BaseModel):
    slug: str
    name: str


class InvitationCreate(BaseModel):
    """One of them: an e-mail (a link goes to it) or a username (answered in the platform)."""

    email: str | None = Field(default=None, max_length=254)
    username: str | None = Field(default=None, max_length=150)


class Invitation(BaseModel):
    id: uuid.UUID
    email: str | None
    username: str | None
    invited_by: str | None
    created_at: datetime
    expires_at: datetime


class InvitationSent(Invitation):
    # An e-mail invitation's link, shown only in this answer: the database keeps the token's hash.
    link: str | None


class InvitationReceived(BaseModel):
    id: uuid.UUID
    project: str
    invited_by: str | None
    expires_at: datetime


class InvitationToken(BaseModel):
    token: str = Field(min_length=20, max_length=200)


class InvitationPreview(BaseModel):
    project: str
    invited_by: str | None
    members: int
    expires_at: datetime
