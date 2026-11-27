"""The status file of a package preparation, which the platform's prep.sh job writes in
PREP_LOGS_DIR/<slug>/<session>.json (INFRA roadmap 3.6), read-only mounted in the API:
{"state": "running" | "done" | "partial" | "failed", "total", "installed",
 "failed": [{"runtime", "package", "reason"}]}. A file that is missing, half written or not that
shape reads as None."""

import json
import uuid
from pathlib import Path
from typing import Any, Protocol

STATES = {"running", "done", "partial", "failed"}


class PrepStatus(Protocol):
    def read(self, slug: str, session_id: uuid.UUID) -> dict[str, Any] | None: ...


def valid(status: Any) -> dict[str, Any] | None:
    if not isinstance(status, dict) or status.get("state") not in STATES:
        return None
    if not all(isinstance(status.get(k), int) for k in ("total", "installed")):
        return None
    failed = status.get("failed")
    if not isinstance(failed, list) or not all(
        isinstance(f, dict) and {"runtime", "package", "reason"} <= set(f) for f in failed
    ):
        return None
    return {
        "state": status["state"],
        "total": status["total"],
        "installed": status["installed"],
        "failed": [{k: str(f[k])[:200] for k in ("runtime", "package", "reason")} for f in failed],
    }


class PrepStatusFiles:
    def __init__(self, root: str) -> None:
        self.root = Path(root)

    def read(self, slug: str, session_id: uuid.UUID) -> dict[str, Any] | None:
        try:
            return valid(json.loads((self.root / slug / f"{session_id}.json").read_text()))
        except OSError, ValueError:
            return None
