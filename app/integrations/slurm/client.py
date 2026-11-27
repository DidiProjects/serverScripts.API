"""slurmrestd v0.0.45 (docs/INTEGRACOES.md, section 1). Every call is made as someone: the person
of the request (submit, get, cancel) or the operator identity (list), with a JWT signed for that
call. Success is judged by the body's `errors`, never by the status alone: measured in INFRA (PR
1.4), a request slurmctld refuses can still answer HTTP 200 with the failure in the body.

The request bodies are the ones the INFRA queue test sends to the real slurmrestd.
"""

from datetime import UTC, datetime
from typing import Any

import httpx

from app.integrations.slurm.jwt import slurm_token
from app.integrations.slurm.port import JobInfo, JobSpec, SlurmError

API = "/slurm/v0.0.45"


def _number(value: Any) -> int | None:
    """slurmrestd's {"set": true, "infinite": false, "number": N} (or a bare number)."""
    if isinstance(value, dict):
        if not value.get("set") or value.get("infinite"):
            return None
        return value.get("number")
    return value if isinstance(value, int) else None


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
    )


class SlurmClient:
    def __init__(
        self,
        base_url: str,
        key: bytes,
        operator: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.key = key
        self.operator = operator
        self.http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"), timeout=httpx.Timeout(15.0, connect=5.0), transport=transport
        )

    async def _call(self, method: str, path: str, as_user: str, json: Any = None, params: Any = None) -> dict:
        response = await self.http.request(
            method,
            API + path,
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

    async def close(self) -> None:
        await self.http.aclose()
