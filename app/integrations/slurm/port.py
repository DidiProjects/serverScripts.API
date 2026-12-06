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
    gpus: int = 0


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
    cpus: int | None = None
    qos: str | None = None
    reason: str | None = None  # why a pending job waits (Resources, Priority, BadConstraints, ...)


@dataclass(frozen=True)
class NodeSize:
    """What Slurm gives a partition: its cores and memory (slurm.conf NODE_CPUS, NODE_MEMORY_MB)."""

    cpus: int
    memory_mb: int

    @property
    def memory_mb_per_cpu(self) -> int:
        # The partitions' MaxMemPerCPU, computed the same way (INFRA images/slurm/entrypoint.sh).
        return self.memory_mb // self.cpus if self.cpus else 0


@dataclass(frozen=True)
class JobUsage:
    """What an ended job used, from accounting: its peak memory and its average busy cores."""

    max_memory_mb: int
    avg_cpus: float


@dataclass(frozen=True)
class JobClass:
    """A QoS: its priority and the most cores its jobs may hold together (GrpTRES cpu; None =
    no limit)."""

    name: str
    priority: int
    max_cpus: int | None


@dataclass(frozen=True)
class Reservation:
    """A Slurm reservation: cores held from `start` to `end` (sessions, services, the AI window)."""

    name: str
    start: datetime
    end: datetime
    cpus: int


class SlurmError(Exception):
    """slurmrestd answered with errors (even under HTTP 200, as it does for a bad token)."""


class Slurm(Protocol):
    async def submit(self, job: JobSpec, as_user: str) -> int: ...

    async def get_job(self, job_id: int, as_user: str) -> JobInfo | None: ...

    async def cancel(self, job_id: int, as_user: str) -> None: ...

    async def list_jobs(self, since: datetime | None = None) -> list[JobInfo]:
        """Every job changed since `since`, as the operator identity (reconciliation)."""
        ...

    async def reservations(self) -> list[Reservation]:
        """Every reservation, as the operator identity (free periods)."""
        ...

    async def partition_size(self, partition: str) -> NodeSize:
        """The cores and memory of the nodes in `partition`, as the operator identity."""
        ...

    async def free_gpus(self, partition: str) -> int:
        """GPUs (GRES gpu) not allocated on the usable nodes of `partition`; 0 on a node without
        any."""
        ...

    async def create_reservation(
        self,
        name: str,
        user: str | None,
        start: datetime,
        minutes: int,
        cpus: int,
        partition: str,
        account: str | None = None,
    ) -> None:
        """Cores of `partition`'s nodes held for `user` alone (a session) or for a Slurm `account`
        (an external service) from `start`, as the operator."""
        ...

    async def delete_reservation(self, name: str) -> None:
        """As the operator; a reservation already gone is not an error."""
        ...

    async def set_time_limit(self, job_id: int, minutes: int) -> None:
        """The job's whole time limit (counted from its start), as the operator: people may only
        lower their own."""
        ...

    async def set_cpus(self, job_id: int, cpus: int, memory_mb_per_cpu: int, as_user: str) -> None:
        """The cores of the person's pending job and, with them, its memory (decision 12.22)."""
        ...

    async def set_comment(self, job_id: int, comment: str) -> None:
        """The job's comment, as the operator: how the IDE learns of an idle warning."""
        ...

    async def job_usage(self, job_id: int) -> JobUsage | None:
        """From slurmdbd, as the operator; None until accounting has the ended job and its steps."""
        ...

    async def set_nodes_state(self, partition: str, state: str, reason: str) -> None:
        """DRAIN or RESUME the nodes of `partition`, as the operator: drained, running jobs go on
        and nothing new starts."""
        ...

    async def set_qos(self, job_id: int, qos: str) -> None:
        """The job's class (QoS), as the operator."""
        ...

    async def classes(self) -> list[JobClass]:
        """Every QoS, from slurmdbd, as the operator."""
        ...

    async def set_class_cpus(self, name: str, max_cpus: int | None) -> None:
        """The QoS's GrpTRES cpu (None removes the limit), as the operator."""
        ...

    async def ensure_account(self, account: str, description: str) -> None:
        """A project's Slurm account under root, so it inherits the classes, as the operator; one
        already there is not an error."""
        ...

    async def set_account_users(self, account: str, users: set[str]) -> None:
        """Exactly `users` associated with `account`, as the operator: the missing are added and the
        others removed (one with a running job stays until it ends)."""
        ...
