"""scripts-worker: the periodic tasks (docs/ARQUITETURA.md, section 6), one process.

Each task runs under a Postgres advisory lock of its own, so a second worker replica stays idle
instead of doing the work twice. A task that fails is logged (its type only) and tried again at
its next interval; it never stops the others.

    python -m app.worker
"""

import asyncio
import zlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.integrations import (
    get_authentik,
    get_batch_files,
    get_client_secrets,
    get_git_gateway,
    get_hub,
    get_job_activity,
    get_key_store,
    get_mailer,
    get_service_relay,
    get_slurm,
    get_storage_gateway,
    get_webhook_sender,
)
from app.core.config import get_settings
from app.core.logging import configure, get_logger
from app.infrastructure.database.session import _sessions
from app.integrations.authentik.port import Authentik
from app.integrations.git_gateway.port import GitGateway
from app.integrations.job_activity import JobActivity
from app.integrations.jupyterhub.port import Hub
from app.integrations.llm_files import BatchFiles
from app.integrations.openbao.client import KeyStore
from app.integrations.service_relay import ServiceRelay
from app.integrations.slurm.port import Slurm
from app.integrations.storage_gateway.port import StorageGateway
from app.integrations.webhook_sender import Sender
from app.repositories.projects import ProjectRepository
from app.repositories.repos import RepoRepository
from app.repositories.settings import SettingsRepository
from app.services.audit import AuditService
from app.services.idle import IdleCheck
from app.services.llm_batches import LlmBatches
from app.services.members import ProjectReconcile
from app.services.notifications import Notifier
from app.services.project_close import ProjectClosing, close_projects
from app.services.repos import sync_repos
from app.services.retention import Retention
from app.services.service_sessions import ServiceSessions
from app.services.sessions import (
    build_session_service,
    end_warnings,
    reconcile,
    start_scheduled,
    usage_report,
)
from app.services.storage import ProjectStorage
from app.services.usage import ProjectUsage
from app.services.webhooks import deliver, started_reservations

log = get_logger(__name__)


@dataclass(frozen=True)
class Task:
    name: str
    interval_seconds: int
    run: Callable[[AsyncSession], Awaitable[object]]

    @property
    def lock_key(self) -> int:
        return zlib.crc32(f"scripts-worker:{self.name}".encode())


async def run_once(task: Task, db: AsyncSession) -> bool:
    """Runs the task if no other worker holds its lock; True when it ran."""
    got = await db.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": task.lock_key})
    if not got:
        return False
    await task.run(db)
    await db.commit()
    return True


def reconcile_projects_task(authentik: Authentik, slurm: Slurm) -> Task:
    async def run(db: AsyncSession) -> object:
        return await ProjectReconcile(authentik, ProjectRepository(db), slurm).run()

    return Task("reconcile_projects", 300, run)


def project_storage_task(keys: KeyStore, gateway: StorageGateway) -> Task:
    async def run(db: AsyncSession) -> object:
        projects = ProjectRepository(db)
        usage = ProjectUsage(projects, gateway, Notifier(db, get_mailer()))
        return await ProjectStorage(projects, keys, gateway, usage).run()

    return Task("project_storage", 60, run)


def start_scheduled_task(hub: Hub, slurm: Slurm) -> Task:
    async def run(db: AsyncSession) -> object:
        return await start_scheduled(build_session_service(db, hub, slurm))

    return Task("start_scheduled", 60, run)


def end_warnings_task(hub: Hub, slurm: Slurm) -> Task:
    async def run(db: AsyncSession) -> object:
        return await end_warnings(build_session_service(db, hub, slurm))

    return Task("end_warnings", 60, run)


def idle_check_task(hub: Hub, slurm: Slurm, activity: JobActivity) -> Task:
    async def run(db: AsyncSession) -> object:
        return await IdleCheck(build_session_service(db, hub, slurm), activity).run()

    return Task("idle_check", 60, run)


def usage_report_task(hub: Hub, slurm: Slurm) -> Task:
    async def run(db: AsyncSession) -> object:
        return await usage_report(build_session_service(db, hub, slurm))

    return Task("usage_report", 60, run)


def close_projects_task(keys: KeyStore, gateway: StorageGateway, authentik: Authentik, slurm: Slurm) -> Task:
    async def run(db: AsyncSession) -> object:
        closing = ProjectClosing(
            ProjectRepository(db),
            AuditService(db),
            gateway,
            keys,
            Notifier(db, get_mailer()),
            authentik,
            slurm,
        )
        return await close_projects(closing)

    return Task("close_projects", 60, run)


def retention_task(keys: KeyStore, gateway: StorageGateway, authentik: Authentik, slurm: Slurm) -> Task:
    async def run(db: AsyncSession) -> object:
        projects = ProjectRepository(db)
        closing = ProjectClosing(
            projects, AuditService(db), gateway, keys, Notifier(db, get_mailer()), authentik, slurm
        )
        return await Retention(projects, SettingsRepository(db), closing).run()

    return Task("retention", 3600, run)


def sync_repos_task(gateway: GitGateway) -> Task:
    async def run(db: AsyncSession) -> object:
        return await sync_repos(RepoRepository(db), gateway)

    return Task("sync_repos", 300, run)


def follow_batches_task(slurm: Slurm, files: BatchFiles) -> Task:
    async def run(db: AsyncSession) -> object:
        settings = get_settings()
        service = LlmBatches(db, slurm, files, AuditService(db), settings.LLM_SLURM_USER, settings.LLM_CPUS)
        return await service.follow()

    return Task("follow_batches", 30, run)


def follow_services_task(slurm: Slurm, relay: ServiceRelay) -> Task:
    async def run(db: AsyncSession) -> object:
        service = ServiceSessions(db, slurm, relay, AuditService(db), get_settings().SERVICE_SLURM_USER)
        return await service.follow()

    # A service that answers is announced within this time; idleness is counted in minutes.
    return Task("follow_services", 15, run)


def webhooks_task(sender: Sender, secrets: KeyStore) -> Task:
    async def run(db: AsyncSession) -> object:
        await started_reservations(db, datetime.now(UTC))
        return await deliver(db, sender, secrets)

    return Task("webhooks", 30, run)


def reconcile_jobs_task(hub: Hub, slurm: Slurm) -> Task:
    async def run(db: AsyncSession) -> object:
        return await reconcile(build_session_service(db, hub, slurm))

    return Task("reconcile_jobs", 10, run)


async def _loop(task: Task) -> None:
    while True:
        try:
            async with _sessions()() as db:
                await run_once(task, db)
        except Exception as error:
            log.error("task failed", extra={"task": task.name, "error_type": type(error).__name__})
        await asyncio.sleep(task.interval_seconds)


async def main() -> None:
    settings = get_settings()
    configure(settings.LOG_LEVEL)
    authentik = get_authentik()
    tasks = [
        reconcile_projects_task(authentik, get_slurm()),
        project_storage_task(get_key_store(), get_storage_gateway()),
        close_projects_task(get_key_store(), get_storage_gateway(), authentik, get_slurm()),
        retention_task(get_key_store(), get_storage_gateway(), authentik, get_slurm()),
        sync_repos_task(get_git_gateway()),
        follow_batches_task(get_slurm(), get_batch_files()),
        follow_services_task(get_slurm(), get_service_relay()),
        webhooks_task(get_webhook_sender(), get_client_secrets()),
        start_scheduled_task(get_hub(), get_slurm()),
        end_warnings_task(get_hub(), get_slurm()),
        usage_report_task(get_hub(), get_slurm()),
        idle_check_task(get_hub(), get_slurm(), get_job_activity()),
        reconcile_jobs_task(get_hub(), get_slurm()),
    ]
    log.info("worker started", extra={"tasks": [t.name for t in tasks]})
    await asyncio.gather(*(_loop(task) for task in tasks))


if __name__ == "__main__":
    asyncio.run(main())
