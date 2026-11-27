"""The single way anything is written to the audit (roadmap 1.3; docs/DADOS.md).

File names may be secret, so they never reach the audit: a file is referred to by its path hash
(path_hash, sha256 of "<slug>/<path>") and its size. The details of an event are checked before
they are written: only short, flat values, under keys that are not about names or paths, and no
string that looks like a path or a file name. An event that fails the check is a programming
error and raises, rather than being quietly stored.
"""

import hashlib
import re
import uuid
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.database.models import AuditEventRow

ActorKind = Literal["person", "admin", "client", "platform"]

_ACTION = re.compile(r"^[a-z][a-z_]*(\.[a-z][a-z_]*)+$")
_HASH = re.compile(r"^[0-9a-f]{64}$")
_FORBIDDEN_KEYS = re.compile(r"(name|path|file|folder|dir|title)", re.IGNORECASE)
# A string with a separator or an extension: what a path or a file name looks like.
_LOOKS_LIKE_A_FILE = re.compile(r"[/\\]|\.[A-Za-z0-9]{1,8}$")
_MAX_STRING = 120


class AuditRejected(ValueError):
    """An audit event that could carry a file name; never stored."""


def path_hash(slug: str, path: str) -> str:
    return hashlib.sha256(f"{slug}/{path}".encode()).hexdigest()


def _check_details(details: dict[str, Any]) -> None:
    for key, value in details.items():
        if _FORBIDDEN_KEYS.search(key):
            raise AuditRejected(f"audit detail key not allowed: {key}")
        values = value if isinstance(value, list) else [value]
        for item in values:
            if isinstance(item, bool | int | float) or item is None:
                continue
            if not isinstance(item, str):
                raise AuditRejected(f"audit detail {key} must be flat")
            if len(item) > _MAX_STRING or _LOOKS_LIKE_A_FILE.search(item):
                raise AuditRejected(f"audit detail {key} looks like a path or a file name")


@dataclass(frozen=True)
class Actor:
    kind: ActorKind
    id: uuid.UUID | None = None


class AuditService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def record(
        self,
        actor: Actor,
        action: str,
        *,
        project_id: uuid.UUID | None = None,
        target_kind: str | None = None,
        target_ref: str | None = None,
        size_bytes: int | None = None,
        details: dict[str, Any] | None = None,
        ip: str | None = None,
    ) -> None:
        if not _ACTION.match(action):
            raise AuditRejected(f"audit action must be like 'file.uploaded': {action}")
        if target_kind == "file" and not (target_ref and _HASH.match(target_ref)):
            raise AuditRejected("a file is audited by its path_hash, never its path")
        if target_ref and target_kind != "file" and _LOOKS_LIKE_A_FILE.search(target_ref):
            raise AuditRejected("audit target_ref looks like a path or a file name")
        _check_details(details or {})
        await self.db.execute(
            insert(AuditEventRow).values(
                actor_kind=actor.kind,
                actor_id=actor.id,
                action=action,
                project_id=project_id,
                target_kind=target_kind,
                target_ref=target_ref,
                size_bytes=size_bytes,
                details=details,
                ip=ip,
            )
        )
