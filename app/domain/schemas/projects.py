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


class ProjectDetail(BaseModel):
    slug: str
    name: str
    kind: str
    members: list[Member]
    disk: Disk
    last_used_at: datetime
    expires_at: datetime
    project_class: str = Field(serialization_alias="class")
    # The session holding the project, once sessions exist (phase 3); null until then.
    lock: None = None


class RepoLink(BaseModel):
    url: str = Field(max_length=200)
    mode: Literal["read", "read_write"] = "read_write"


class Repo(BaseModel):
    id: uuid.UUID
    url: str
    mode: str
    linked_by: str | None
    created_at: datetime
