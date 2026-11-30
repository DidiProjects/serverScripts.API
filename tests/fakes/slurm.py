import itertools
from dataclasses import replace
from datetime import datetime, timedelta

from app.integrations.slurm.port import JobInfo, JobSpec, Reservation, SlurmError


class FakeSlurm:
    """Jobs in memory. Each person sees and cancels only their own jobs, as slurmctld enforces;
    the tests move jobs between states with `set_state`."""

    def __init__(self, first_id: int = 100) -> None:
        self.jobs: dict[int, tuple[JobSpec, str, JobInfo]] = {}
        self._ids = itertools.count(first_id)
        self.reservation_list: list[Reservation] = []
        self.node_cpus: dict[str, int] = {"ide": 16, "ide-net": 16}
        self.reservation_users: dict[str, str] = {}
        self.refuse_reservations = False

    async def submit(self, job: JobSpec, as_user: str) -> int:
        job_id = next(self._ids)
        self.jobs[job_id] = (
            job,
            as_user,
            JobInfo(job_id=job_id, state="PENDING", user=as_user, partition=job.partition, cpus=job.cpus),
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

    async def partition_cpus(self, partition: str) -> int:
        return self.node_cpus.get(partition, 0)

    async def create_reservation(
        self, name: str, user: str, start: datetime, minutes: int, cpus: int, partition: str
    ) -> None:
        if self.refuse_reservations:
            raise SlurmError("slurmrestd POST /reservation -> 200 2016: Requested nodes are busy")
        self.reservation_list.append(Reservation(name, start, start + timedelta(minutes=minutes), cpus))
        self.reservation_users[name] = user

    async def delete_reservation(self, name: str) -> None:
        self.reservation_list = [r for r in self.reservation_list if r.name != name]
        self.reservation_users.pop(name, None)

    def set_state(self, job_id: int, state: str, **changes) -> None:
        spec, user, info = self.jobs[job_id]
        self.jobs[job_id] = (spec, user, replace(info, state=state, **changes))
