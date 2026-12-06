"""slurmrestd v0.0.45 (docs/INTEGRACOES.md, section 1). Every call is made as someone: the person
of the request (submit, get, cancel) or the operator identity (list), with a JWT signed for that
call. Success is judged by the body's `errors`, never by the status alone: measured in INFRA (PR
1.4), a request slurmctld refuses can still answer HTTP 200 with the failure in the body.

The request bodies are the ones the INFRA queue test sends to the real slurmrestd.
"""

import re
from datetime import UTC, datetime
from typing import Any

import httpx

from app.core.logging import get_logger
from app.integrations.slurm.jwt import slurm_token
from app.integrations.slurm.port import (
    JobClass,
    JobInfo,
    JobSpec,
    JobUsage,
    NodeSize,
    Reservation,
    SlurmError,
)

log = get_logger(__name__)

API = "/slurm/v0.0.45"
DB_API = "/slurmdb/v0.0.45"


def _number(value: Any) -> int | None:
    """slurmrestd's {"set": true, "infinite": false, "number": N} (or a bare number)."""
    if isinstance(value, dict):
        if not value.get("set") or value.get("infinite"):
            return None
        return value.get("number")
    return value if isinstance(value, int) else None


# A node in any of these takes no new job: its GPUs are not on offer.
UNUSABLE = {"DOWN", "DRAIN", "FAIL", "FUTURE", "NOT_RESPONDING"}


def _gpus(gres: Any) -> int:
    """GPUs in slurmrestd's gres strings: "gpu:2", "gpu:gtx1660:1(S:0)", "gpu:0(IDX:N/A)"; a type
    with no count is one."""
    if not isinstance(gres, str):
        return 0
    total = 0
    for item in re.sub(r"\([^)]*\)", "", gres).split(","):
        parts = item.strip().split(":")
        if parts[0] != "gpu":
            continue
        total += int(parts[-1]) if len(parts) > 1 and parts[-1].isdigit() else 1
    return total


def _time(value: Any) -> datetime | None:
    seconds = _number(value)
    return datetime.fromtimestamp(seconds, UTC) if seconds else None


def _job(raw: dict[str, Any]) -> JobInfo:
    state = raw.get("job_state")
    if isinstance(state, list):
        state = state[0] if state else "UNKNOWN"
    exit_code = raw.get("exit_code")
    code = None
    if isinstance(exit_code, dict):
        rc, signal = _number(exit_code.get("return_code")), _number((exit_code.get("signal") or {}).get("id"))
        if rc is not None:
            code = f"{rc}:{signal or 0}"
    return JobInfo(
        job_id=raw["job_id"],
        state=state or "UNKNOWN",
        user=raw.get("user_name"),
        partition=raw.get("partition"),
        start_time=_time(raw.get("start_time")),
        end_time=_time(raw.get("end_time")),
        comment=raw.get("comment") or None,
        exit_code=code,
        cpus=_number(raw.get("cpus")),
        qos=raw.get("qos") or None,
        reason=raw.get("state_reason") or None,
    )


def _usage(raw: dict[str, Any]) -> JobUsage | None:
    """slurmdbd's job: CPU time over elapsed time, and the largest step's peak memory, in bytes.
    The peak is under tres.requested.max (Slurm's TRESUsageInMax, sacct's MaxRSS); tres.consumed is
    TRESUsageOut, the disk writes, with no "mem" at all (measured on the VM, 2026-12-02: every
    session showed 0 GB). A job still being accounted gives None: no elapsed time, no steps, or
    neither CPU time nor memory yet (asked right at the end, both read 0 and were kept as real)."""
    time = raw.get("time") or {}
    elapsed = _number(time.get("elapsed")) or 0
    total = time.get("total") or {}
    cpu_seconds = (_number(total.get("seconds")) or 0) + (_number(total.get("microseconds")) or 0) / 1e6
    steps = raw.get("steps") or []
    if elapsed <= 0 or not steps:
        return None
    peak = 0
    for step in steps:
        for tres in ((step.get("tres") or {}).get("requested") or {}).get("max") or []:
            if tres.get("type") == "mem":
                peak = max(peak, _number(tres.get("count")) or 0)
    if cpu_seconds <= 0 and peak <= 0:
        return None
    return JobUsage(max_memory_mb=peak // (1024 * 1024), avg_cpus=round(cpu_seconds / elapsed, 2))


class SlurmClient:
    def __init__(
        self,
        base_url: str,
        key: bytes,
        operator: str,
        transport: httpx.AsyncBaseTransport | None = None,
        cluster: str = "exec",
    ) -> None:
        self.key = key
        self.operator = operator
        # ClusterName in INFRA's slurm.conf: accounts and associations are per cluster.
        self.cluster = cluster
        self.http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"), timeout=httpx.Timeout(15.0, connect=5.0), transport=transport
        )

    async def _call(
        self, method: str, path: str, as_user: str, json: Any = None, params: Any = None, db: bool = False
    ) -> dict:
        response = await self.http.request(
            method,
            (DB_API if db else API) + path,
            json=json,
            params=params,
            headers={"X-SLURM-USER-NAME": as_user, "X-SLURM-USER-TOKEN": slurm_token(self.key, as_user)},
        )
        try:
            body = response.json()
        except ValueError:
            body = {}
        errors = body.get("errors") or []
        if response.status_code >= 400 or errors:
            # The error numbers and descriptions only: the request is not echoed.
            summary = "; ".join(
                f"{e.get('error_number')}: {e.get('description') or e.get('error')}" for e in errors
            )
            raise SlurmError(
                f"slurmrestd {method} {path.split('?')[0]} -> {response.status_code} {summary}".strip()
            )
        return body

    async def submit(self, job: JobSpec, as_user: str) -> int:
        body = {
            "job": {
                "name": job.name,
                "script": job.script,
                "partition": job.partition,
                "qos": job.qos,
                "account": job.account,
                "cpus_per_task": job.cpus,
                "time_limit": {"set": True, "number": job.time_limit_minutes},
                "current_working_directory": job.working_directory,
                "standard_output": job.standard_output,
                "environment": [f"{k}={v}" for k, v in {"PATH": "/usr/bin:/bin", **job.environment}.items()],
            }
        }
        if job.gpus:
            body["job"]["tres_per_job"] = f"gres/gpu:{job.gpus}"
        reply = await self._call("POST", "/job/submit", as_user, json=body)
        return int(reply["job_id"])

    async def get_job(self, job_id: int, as_user: str) -> JobInfo | None:
        try:
            reply = await self._call("GET", f"/job/{job_id}", as_user)
        except SlurmError as error:
            # A job slurmctld no longer keeps ("Invalid job id"): gone, not a failure.
            if "2017" in str(error) or "Invalid job id" in str(error):
                return None
            raise
        jobs = reply.get("jobs") or []
        return _job(jobs[0]) if jobs else None

    async def cancel(self, job_id: int, as_user: str) -> None:
        await self._call("DELETE", f"/job/{job_id}", as_user)

    async def list_jobs(self, since: datetime | None = None) -> list[JobInfo]:
        params = {"update_time": int(since.timestamp())} if since else None
        reply = await self._call("GET", "/jobs/", self.operator, params=params)
        return [_job(raw) for raw in reply.get("jobs") or []]

    async def reservations(self) -> list[Reservation]:
        reply = await self._call("GET", "/reservations/", self.operator)
        result = []
        for raw in reply.get("reservations") or []:
            start, end = _time(raw.get("start_time")), _time(raw.get("end_time"))
            cpus = _number(raw.get("core_count"))
            if start and end and cpus:
                result.append(Reservation(name=raw.get("name", ""), start=start, end=end, cpus=cpus))
        return result

    async def partition_size(self, partition: str) -> NodeSize:
        nodes = await self._partition_nodes(partition)
        return NodeSize(
            cpus=sum(_number(node.get("cpus")) or 0 for node in nodes),
            memory_mb=sum(_number(node.get("real_memory")) or 0 for node in nodes),
        )

    async def free_gpus(self, partition: str) -> int:
        free = 0
        for node in await self._partition_nodes(partition):
            if UNUSABLE & set(node.get("state") or []):
                continue
            free += max(_gpus(node.get("gres")) - _gpus(node.get("gres_used")), 0)
        return free

    async def _partition_nodes(self, partition: str) -> list[dict[str, Any]]:
        reply = await self._call("GET", "/nodes/", self.operator)
        return [node for node in reply.get("nodes") or [] if partition in (node.get("partitions") or [])]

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
        # The body the INFRA queue test sends (step 6): cores on the partition's nodes, one person.
        nodes = ",".join(node["name"] for node in await self._partition_nodes(partition))
        holder = {"users": [user]} if user else {"accounts": [account]}
        body = {
            "name": name,
            **holder,
            "node_list": nodes,
            "core_count": {"set": True, "number": cpus},
            "start_time": {"set": True, "number": int(start.timestamp())},
            "duration": {"set": True, "number": minutes},
        }
        await self._call("POST", "/reservation", self.operator, json=body)

    async def delete_reservation(self, name: str) -> None:
        try:
            await self._call("DELETE", f"/reservation/{name}", self.operator)
        except SlurmError as error:
            if "not found" in str(error).lower() or "invalid reservation" in str(error).lower():
                return
            raise

    async def set_time_limit(self, job_id: int, minutes: int) -> None:
        # A flat job description, as the INFRA queue test sends for the operator's job update.
        await self._call(
            "POST", f"/job/{job_id}", self.operator, json={"time_limit": {"set": True, "number": minutes}}
        )

    async def set_cpus(self, job_id: int, cpus: int, memory_mb_per_cpu: int, as_user: str) -> None:
        # cpus_per_task alone left the per-node minimum and the memory of the submitted size: job 27
        # went from 16 to 4 cores but kept MinCPUsNode=16, mem=39776M, and never fit the 14-core
        # node (BadConstraints, 2026-12-04). The body the INFRA queue test sends.
        await self._call(
            "POST",
            f"/job/{job_id}",
            as_user,
            json={
                "cpus_per_task": cpus,
                "minimum_cpus": cpus,
                "minimum_cpus_per_node": cpus,
                "memory_per_cpu": {"set": True, "infinite": False, "number": memory_mb_per_cpu},
            },
        )

    async def set_comment(self, job_id: int, comment: str) -> None:
        # The call and body the INFRA queue test makes for the idle notice.
        await self._call("POST", f"/job/{job_id}", self.operator, json={"comment": comment})

    async def job_usage(self, job_id: int) -> JobUsage | None:
        try:
            reply = await self._call("GET", f"/job/{job_id}", self.operator, db=True)
        except SlurmError as error:
            if "not found" in str(error).lower() or "2017" in str(error):
                return None
            raise
        jobs = reply.get("jobs") or []
        return _usage(jobs[0]) if jobs else None

    async def set_nodes_state(self, partition: str, state: str, reason: str) -> None:
        for node in await self._partition_nodes(partition):
            await self._call(
                "POST", f"/node/{node['name']}", self.operator, json={"state": [state], "reason": reason}
            )

    async def set_qos(self, job_id: int, qos: str) -> None:
        await self._call("POST", f"/job/{job_id}", self.operator, json={"qos": qos})

    async def classes(self) -> list[JobClass]:
        reply = await self._call("GET", "/qos/", self.operator, db=True)
        result = []
        for raw in reply.get("qos") or []:
            total = ((((raw.get("limits") or {}).get("max") or {}).get("tres") or {}).get("total")) or []
            cpus = next((_number(t.get("count")) for t in total if t.get("type") == "cpu"), None)
            priority = _number(raw.get("priority")) or 0
            result.append(JobClass(name=raw.get("name", ""), priority=priority, max_cpus=cpus))
        return result

    async def set_class_cpus(self, name: str, max_cpus: int | None) -> None:
        # GrpTRES is limits.max.tres.total in slurmdbd's QoS; -1 clears a TRES limit.
        count = max_cpus if max_cpus is not None else -1
        body = {
            "qos": [{"name": name, "limits": {"max": {"tres": {"total": [{"type": "cpu", "count": count}]}}}}]
        }
        await self._call("POST", "/qos/", self.operator, json=body, db=True)

    # Measured against slurmrestd 26.05 (2026-12-02): adding what exists answers 304 with no errors;
    # users_association needs "user" although the document marks it optional (422 without it), and
    # {} leaves each person's default account alone; a delete of what is not there answers 304.
    async def ensure_account(self, account: str, description: str) -> None:
        body = {
            "association_condition": {"accounts": [account], "clusters": [self.cluster]},
            "account": {"description": description, "organization": "exec"},
        }
        await self._call("POST", "/accounts_association/", self.operator, json=body, db=True)

    async def set_account_users(self, account: str, users: set[str]) -> None:
        body = await self._call(
            "GET",
            "/associations/",
            self.operator,
            params={"account": account, "cluster": self.cluster},
            db=True,
        )
        current = {a["user"] for a in body.get("associations") or [] if a.get("user")}
        missing = sorted(users - current)
        if missing:
            condition = {"accounts": [account], "users": missing, "clusters": [self.cluster]}
            await self._call(
                "POST",
                "/users_association/",
                self.operator,
                json={"association_condition": condition, "user": {}},
                db=True,
            )
        for user in sorted(current - users):
            try:
                await self._call(
                    "DELETE",
                    "/associations/",
                    self.operator,
                    params={"account": account, "user": user, "cluster": self.cluster},
                    db=True,
                )
            except SlurmError as error:
                # slurmdbd keeps an association while a job of it runs; the next sync removes it.
                log.warning("association kept for now", extra={"account": account, "error": str(error)})

    async def close(self) -> None:
        await self.http.aclose()
