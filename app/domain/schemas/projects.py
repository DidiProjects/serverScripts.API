from datetime import datetime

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
