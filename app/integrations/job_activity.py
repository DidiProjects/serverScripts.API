"""The CPU time of a running session job, which the platform's activity agent in slurmd writes as
root every 30 s in ACTIVITY_DIR/<job id>.json, read-only mounted in the API:
{"cpu_seconds": <the job cgroup's usage_usec / 1e6>, "at": <epoch seconds>}.

The agent, not sstat (plan section 8.3 names both): sstat would need a Slurm client of the
cluster's version in this image and slurmd accepting the JWT, and the session cannot write here,
so a person cannot fake activity. A file that is missing, half written or not that shape reads
as None.
"""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from app.domain.idle import Sample


class JobActivity(Protocol):
    def read(self, job_id: int) -> Sample | None: ...


def valid(raw: object) -> Sample | None:
    if not isinstance(raw, dict):
        return None
    seconds, at = raw.get("cpu_seconds"), raw.get("at")
    if not all(isinstance(v, int | float) and not isinstance(v, bool) and v >= 0 for v in (seconds, at)):
        return None
    return Sample(float(seconds), datetime.fromtimestamp(at, UTC))


class JobActivityFiles:
    def __init__(self, root: str) -> None:
        self.root = Path(root)

    def read(self, job_id: int) -> Sample | None:
        try:
            return valid(json.loads((self.root / f"{int(job_id)}.json").read_text()))
        except OSError, ValueError:
            return None
