from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol


@dataclass(frozen=True)
class JobSpec:
    """What the API submits: package preparations and AI batches (sessions go through the hub)."""

    name: str
    script: str
    partition: str
    qos: str
    account: str
    cpus: int
    time_limit_minutes: int
    working_directory: str
    standard_output: str
    environment: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class JobInfo:
    job_id: int
    state: str  # PENDING, RUNNING, COMPLETED, FAILED, CANCELLED, TIMEOUT, ...
    user: str | None = None
    partition: str | None = None
    start_time: datetime | None = None  # expected while pending, actual once running
    end_time: datetime | None = None
    comment: str | None = None
    exit_code: str | None = None  # "<code>:<signal>"


class SlurmError(Exception):
    """slurmrestd answered with errors (even under HTTP 200, as it does for a bad token)."""


class Slurm(Protocol):
    async def submit(self, job: JobSpec, as_user: str) -> int: ...

    async def get_job(self, job_id: int, as_user: str) -> JobInfo | None: ...

    async def cancel(self, job_id: int, as_user: str) -> None: ...

    async def list_jobs(self, since: datetime | None = None) -> list[JobInfo]:
        """Every job changed since `since`, as the operator identity (reconciliation)."""
        ...
