import itertools
from dataclasses import replace
from datetime import datetime, timedelta

from app.integrations.slurm.port import (
    JobClass,
    JobInfo,
    JobSpec,
    JobUsage,
    NodeSize,
    Reservation,
    SlurmError,
)


class FakeSlurm:
    """Jobs in memory. Each person sees and cancels only their own jobs, as slurmctld enforces;
    the tests move jobs between states with `set_state`."""

    def __init__(self, first_id: int = 100) -> None:
        self.jobs: dict[int, tuple[JobSpec, str, JobInfo]] = {}
        self._ids = itertools.count(first_id)
        self.reservation_list: list[Reservation] = []
        self.node_cpus: dict[str, int] = {"ide": 16, "ide-net": 16}
        self.memory_mb_per_cpu = 2457
        # GPUs not allocated, by partition: none until a node has a card.
        self.gpus: dict[str, int] = {}
        self.refuse_nodes = False
        # The memory per core each set_cpus sent, by job.
        self.job_memory_per_cpu: dict[int, int] = {}
        self.reservation_users: dict[str, str] = {}
        self.refuse_reservations = False
        self.time_limits: dict[int, int] = {}
        self.comments: dict[int, str] = {}
        self.usage: dict[int, JobUsage] = {}
        self.node_states: dict[str, tuple[str, str]] = {}
        # Slurm accounts and the people associated with each (sync_members).
        self.accounts: dict[str, set[str]] = {}
        self.refuse_accounts = False
        self.class_list: dict[str, JobClass] = {
            "alta": JobClass("alta", 1000, None),
            "normal": JobClass("normal", 100, None),
            "fundo": JobClass("fundo", 0, None),
        }

    async def submit(self, job: JobSpec, as_user: str) -> int:
        job_id = next(self._ids)
        self.jobs[job_id] = (
            job,
            as_user,
            JobInfo(
                job_id=job_id,
                state="PENDING",
                user=as_user,
                partition=job.partition,
                cpus=job.cpus,
                qos=job.qos,
            ),
        )
        return job_id

    def _own(self, job_id: int, as_user: str) -> JobInfo | None:
        entry = self.jobs.get(job_id)
        if entry is None:
            return None
        if entry[1] != as_user:
            raise SlurmError(f"slurmrestd: job {job_id} belongs to another user")
        return entry[2]

    async def get_job(self, job_id: int, as_user: str) -> JobInfo | None:
        return self._own(job_id, as_user)

    async def cancel(self, job_id: int, as_user: str) -> None:
        if self._own(job_id, as_user) is not None:
            self.set_state(job_id, "CANCELLED")

    async def list_jobs(self, since: datetime | None = None) -> list[JobInfo]:
        return [info for _, _, info in self.jobs.values()]

    async def reservations(self) -> list[Reservation]:
        return list(self.reservation_list)

    async def partition_size(self, partition: str) -> NodeSize:
        if self.refuse_nodes:
            raise SlurmError("slurmrestd GET /nodes/ -> 500")
        cpus = self.node_cpus.get(partition, 0)
        return NodeSize(cpus=cpus, memory_mb=cpus * self.memory_mb_per_cpu)

    async def free_gpus(self, partition: str) -> int:
        if self.refuse_nodes:
            raise SlurmError("slurmrestd GET /nodes/ -> 500")
        return self.gpus.get(partition, 0)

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
        if self.refuse_reservations:
            raise SlurmError("slurmrestd POST /reservation -> 200 2016: Requested nodes are busy")
        self.reservation_list.append(Reservation(name, start, start + timedelta(minutes=minutes), cpus))
        self.reservation_users[name] = user or f"account:{account}"

    async def delete_reservation(self, name: str) -> None:
        self.reservation_list = [r for r in self.reservation_list if r.name != name]
        self.reservation_users.pop(name, None)

    async def set_time_limit(self, job_id: int, minutes: int) -> None:
        if job_id not in self.jobs:
            raise SlurmError(f"slurmrestd POST /job/{job_id} -> 200 2017: Invalid job id specified")
        self.time_limits[job_id] = minutes

    async def set_cpus(self, job_id: int, cpus: int, memory_mb_per_cpu: int, as_user: str) -> None:
        if self._own(job_id, as_user) is None:
            raise SlurmError(f"slurmrestd POST /job/{job_id} -> 200 2017: Invalid job id specified")
        spec, user, info = self.jobs[job_id]
        if info.state != "PENDING":
            raise SlurmError(f"slurmrestd POST /job/{job_id} -> 200 2016: Job is no longer pending")
        self.jobs[job_id] = (replace(spec, cpus=cpus), user, replace(info, cpus=cpus))
        self.job_memory_per_cpu[job_id] = memory_mb_per_cpu

    async def set_comment(self, job_id: int, comment: str) -> None:
        if job_id not in self.jobs:
            raise SlurmError(f"slurmrestd POST /job/{job_id} -> 200 2017: Invalid job id specified")
        self.comments[job_id] = comment

    async def job_usage(self, job_id: int) -> JobUsage | None:
        return self.usage.get(job_id)

    async def set_nodes_state(self, partition: str, state: str, reason: str) -> None:
        self.node_states[partition] = (state, reason)

    async def set_qos(self, job_id: int, qos: str) -> None:
        if job_id not in self.jobs:
            raise SlurmError(f"slurmrestd POST /job/{job_id} -> 200 2017: Invalid job id specified")
        spec, user, info = self.jobs[job_id]
        self.jobs[job_id] = (replace(spec, qos=qos), user, replace(info, qos=qos))

    async def classes(self) -> list[JobClass]:
        return list(self.class_list.values())

    async def set_class_cpus(self, name: str, max_cpus: int | None) -> None:
        self.class_list[name] = replace(self.class_list[name], max_cpus=max_cpus)

    async def ensure_account(self, account: str, description: str) -> None:
        if self.refuse_accounts:
            raise SlurmError("slurmrestd POST /accounts_association/ -> 500")
        self.accounts.setdefault(account, set())

    async def set_account_users(self, account: str, users: set[str]) -> None:
        if account not in self.accounts:
            raise SlurmError(f"slurmrestd: no account {account}")
        self.accounts[account] = set(users)

    def set_state(self, job_id: int, state: str, **changes) -> None:
        spec, user, info = self.jobs[job_id]
        self.jobs[job_id] = (spec, user, replace(info, state=state, **changes))
