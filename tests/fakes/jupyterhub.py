from dataclasses import replace
from typing import Any

from app.integrations.jupyterhub.port import HubError, ServerStatus
from tests.fakes.slurm import FakeSlurm


class FakeHub:
    """Named servers in memory. Starting one submits its job to the fake Slurm, as batchspawner
    does; the tests then move the job and mark the server ready."""

    def __init__(self, slurm: FakeSlurm, fail: bool = False) -> None:
        self.slurm = slurm
        self.fail = fail
        self.servers: dict[tuple[str, str], ServerStatus] = {}
        self.options: dict[tuple[str, str], dict[str, Any]] = {}

    async def start(self, user: str, server: str, options: dict[str, Any]) -> None:
        if self.fail:
            raise HubError("hub: starting the server answered 500")
        from app.integrations.slurm.port import JobSpec

        job_id = await self.slurm.submit(
            JobSpec(
                f"sess-{user}",
                "",
                "ide-net" if options.get("internet") else "ide",
                options["qos"],
                options["account"],
                options["cpus"],
                int(options["hours"] * 60),
                "/tmp",  # noqa: S108  (the job's cwd on the node)
                "/dev/null",
            ),
            user,
        )
        self.options[(user, server)] = options
        self.servers[(user, server)] = ServerStatus(False, "spawn", f"/user/{user}/{server}/", None, job_id)

    async def server(self, user: str, server: str) -> ServerStatus | None:
        return self.servers.get((user, server))

    async def stop(self, user: str, server: str) -> None:
        status = self.servers.pop((user, server), None)
        if status and status.job_id:
            await self.slurm.cancel(status.job_id, user)

    def mark_ready(self, user: str, server: str) -> None:
        self.servers[(user, server)] = replace(self.servers[(user, server)], ready=True, pending=None)
