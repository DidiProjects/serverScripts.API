from datetime import timedelta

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
    cpus_default: int
    # Read from Slurm; None while the queue does not answer.
    memory_mb_per_cpu: int | None
    hours: tuple[int, int]
    # The same limits as ISO 8601 durations, which the portal's hh:mm field uses; steps of 15 min.
    duration: tuple[timedelta, timedelta]
    duration_default: timedelta
    concurrent_sessions: int
    weekly_scheduled_hours: int
    # Projects a person may be in (admin_settings project.max_per_person).
    projects: int


class Me(BaseModel):
    username: str
    display_name: str | None
    is_admin: bool
    projects: list[ProjectSummary]
    limits: Limits
