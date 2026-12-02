from pydantic import BaseModel


class IdeOption(BaseModel):
    id: str
    name: str
    available: bool


class ProjectSummary(BaseModel):
    slug: str
    name: str
    kind: str
    members: int


class Limits(BaseModel):
    cpus: tuple[int, int]
    memory_mb_per_cpu: int
    hours: tuple[int, int]
    concurrent_sessions: int
    weekly_scheduled_hours: int


class Me(BaseModel):
    username: str
    display_name: str | None
    is_admin: bool
    projects: list[ProjectSummary]
    limits: Limits
