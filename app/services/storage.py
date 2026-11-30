"""A project's storage (roadmap 7.1): its key in OpenBao and its encrypted folder under its quota,
made by the storage-gateway, for every project sync_members found; then what XFS counts as used.

Each step can be repeated, so a run that fails halfway is simply retried by the next one:
- the key is read before it is created, so a folder made with a key is never paired with another;
- the gateway's `exists` means an earlier run made the folder (with that same key) and only the
  database missed it.
The key never leaves this process except in the gateway's header, and is never logged.
"""

from dataclasses import dataclass
from datetime import UTC, datetime

from app.core.logging import get_logger
from app.integrations.openbao.client import KeyStore, KeyStoreError
from app.integrations.storage_gateway.port import GatewayRefused, StorageGateway
from app.repositories.projects import ProjectRepository

log = get_logger(__name__)


@dataclass
class StorageResult:
    made: int = 0
    pending: int = 0
    measured: int = 0


class ProjectStorage:
    def __init__(self, projects: ProjectRepository, keys: KeyStore, gateway: StorageGateway) -> None:
        self.projects = projects
        self.keys = keys
        self.gateway = gateway

    async def run(self, now: datetime | None = None) -> StorageResult:
        now = now or datetime.now(UTC)
        result = StorageResult()
        for project in await self.projects.storage_pending():
            try:
                key = await self.keys.get(project.slug) or await self.keys.create(project.slug)
                try:
                    await self.gateway.platform(
                        "create", project.slug, key=key, quota_bytes=project.quota_bytes
                    )
                except GatewayRefused as refused:
                    if refused.code != "exists":
                        raise
                await self.projects.mark_storage_ready(project.id, now)
                result.made += 1
                log.info("project storage made", extra={"project": project.slug})
            except (KeyStoreError, GatewayRefused) as error:
                result.pending += 1
                log.warning(
                    "project storage not made yet",
                    extra={"project": project.slug, "error": getattr(error, "code", type(error).__name__)},
                )
        for project in await self.projects.storage_ready():
            try:
                usage = await self.gateway.platform("quota", project.slug)
            except GatewayRefused as refused:
                log.warning("project usage unknown", extra={"project": project.slug, "error": refused.code})
                continue
            await self.projects.set_used_bytes(project.id, int(usage["used"]))
            result.measured += 1
        return result
