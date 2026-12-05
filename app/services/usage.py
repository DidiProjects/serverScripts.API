"""What a project uses on disk: always what XFS counts against its quota (the storage-gateway's
`quota`), the number that actually stops a write. Measured by the worker every minute and right
after an upload or a delete; a change is announced so open screens follow without reloading.

Summing the files instead (the gateway's `usage`) left out folders and metadata: on 2026-12-04 an
8 MB upload showed 914 MB, then 916 MB a minute later with nothing changed."""

from app.core.logging import get_logger
from app.infrastructure.database.models import ProjectRow
from app.integrations.storage_gateway.port import GatewayRefused, StorageGateway
from app.repositories.projects import ProjectRepository
from app.services.notifications import Notifier

log = get_logger(__name__)


class ProjectUsage:
    def __init__(self, projects: ProjectRepository, gateway: StorageGateway, notifier: Notifier) -> None:
        self.projects = projects
        self.gateway = gateway
        self.notifier = notifier

    async def measure(self, project: ProjectRow) -> int | None:
        """The bytes used now, stored and announced when they changed; None when the gateway did
        not answer (the stored number stays, and the worker tries again within a minute)."""
        slug, before, quota = project.slug, project.used_bytes, project.quota_bytes
        try:
            usage = await self.gateway.platform("quota", slug)
        except GatewayRefused as refused:
            log.warning("project usage unknown", extra={"project": slug, "error": refused.code})
            return None
        used = int(usage["used"])
        if used != before:
            await self.projects.set_used_bytes(project.id, used)
            await self.notifier.event(
                {"project": slug, "admin": True},
                "project.usage_changed",
                {"project": slug, "used": used, "quota": quota},
            )
        return used
