"""Closing a project (roadmap 7.2): by any member, by the admin or by retention (7.3).

The project first goes to `closing`, which the session routes no longer see (require_member reads
active projects), and only if no session of it is open, waiting or scheduled; otherwise 409
project_in_use. Then the key in OpenBao is destroyed and the files by the storage-gateway, in that
order: once the key is gone the ciphertext is unreadable even if removing it fails, and removing it
needs no key, so the retry still can. Then the mirror group in authentik goes (its name must be free
for a new project of the same name) and the Slurm account keeps no member. A step that fails leaves
the project in `closing`, and the worker's close_projects tries again. At the end the project is
`closed`, its pending invitations revoked, and the members get project.closed and an e-mail."""

import uuid
from datetime import UTC, datetime
from typing import Literal

from sqlalchemy import func, select, text, update

from app.core.errors import ProjectInUse
from app.core.logging import get_logger
from app.domain.session_state import LIVE
from app.infrastructure.database.models import PersonRow, ProjectRow, SessionRow
from app.integrations.authentik.port import Authentik, AuthentikError
from app.integrations.openbao.client import KeyStore, KeyStoreError
from app.integrations.slurm.port import Slurm, SlurmError
from app.integrations.storage_gateway.port import GatewayRefused, StorageGateway
from app.repositories.invitations import InvitationRepository
from app.repositories.projects import ProjectRepository
from app.services.audit import Actor, AuditService
from app.services.notifications import Notifier
from app.services.sessions import SCHEDULE_LOCK

log = get_logger(__name__)
Reason = Literal["member", "admin", "retention"]
BY = {"admin": "o administrador", "retention": "falta de uso, ao fim do prazo de retenção"}


class ProjectClosing:
    def __init__(
        self,
        projects: ProjectRepository,
        audit: AuditService,
        gateway: StorageGateway,
        keys: KeyStore,
        notifier: Notifier,
        authentik: Authentik | None = None,
        slurm: Slurm | None = None,
    ) -> None:
        self.projects = projects
        self.db = projects.db
        self.audit = audit
        self.gateway = gateway
        self.keys = keys
        self.notifier = notifier
        self.authentik = authentik
        self.slurm = slurm

    async def start(
        self, project: ProjectRow, actor: Actor, reason: Reason, now: datetime | None = None
    ) -> None:
        """Marks the project closing, or 409 if a session holds it. Under the scheduling lock, so
        no booking slips in between the check and the mark."""
        now = now or datetime.now(UTC)
        project_id, slug = project.id, project.slug
        await self.db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": SCHEDULE_LOCK})
        holding = await self.db.scalar(
            select(func.count()).where(
                SessionRow.project_id == project_id, SessionRow.state.in_([s.value for s in LIVE])
            )
        )
        if holding:
            raise ProjectInUse("O projeto tem sessão aberta, na fila ou agendada; encerre-a antes.")
        await self.db.execute(
            update(ProjectRow)
            .where(ProjectRow.id == project_id, ProjectRow.state == "active")
            .values(state="closing", closed_by=actor.id, close_reason=reason)
        )
        await self.audit.record(
            actor, "project.close_requested", project_id=project_id, target_kind="project", target_ref=slug
        )
        await self.db.commit()

    async def finish(self, project_id: uuid.UUID, now: datetime | None = None) -> bool:
        """Destroys the files and the key of a closing project; True once it is closed."""
        now = now or datetime.now(UTC)
        project = await self.db.scalar(
            select(ProjectRow).where(ProjectRow.id == project_id, ProjectRow.state == "closing")
        )
        if project is None:
            return False
        slug, name, reason, closer = project.slug, project.name, project.close_reason, project.closed_by
        try:
            await self.keys.destroy(slug)
        except KeyStoreError as error:
            log.error(
                "project key not destroyed", extra={"project": slug, "error_type": type(error).__name__}
            )
            return False
        try:
            await self.gateway.platform("destroy", slug, confirm=slug)
        except GatewayRefused as error:
            if error.code != "not_found":  # never created, or already gone: nothing to destroy
                log.error("project files not destroyed", extra={"project": slug, "code": error.code})
                return False
        if project.authentik_group and self.authentik is not None:
            try:
                await self.authentik.delete_group(project.authentik_group)
            except AuthentikError as error:
                log.error(
                    "mirror group not deleted", extra={"project": slug, "error_type": type(error).__name__}
                )
                return False
        if self.slurm is not None:
            try:
                await self.slurm.set_account_users(f"proj-{slug}", set())
            except SlurmError as error:
                log.warning("slurm account not emptied", extra={"project": slug, "error": str(error)})
        await InvitationRepository(self.db).revoke_all(project_id, now)
        await self.db.execute(
            update(ProjectRow).where(ProjectRow.id == project_id).values(state="closed", closed_at=now)
        )
        await self.audit.record(
            Actor("platform"), "project.closed", project_id=project_id, target_kind="project", target_ref=slug
        )
        await self.notifier.event({"project": slug}, "project.closed", {"project": slug, "reason": reason})
        by = BY.get(reason or "")
        if by is None:
            person = await self.db.scalar(select(PersonRow).where(PersonRow.id == closer)) if closer else None
            by = (person.display_name or person.username) if person else "um membro"
        for member in await self.projects.members(project_id):
            await self.notifier.email(member.email, "project_closed", project=name, by=by)
        await self.db.commit()
        return True

    async def pending(self) -> list[uuid.UUID]:
        return list(await self.db.scalars(select(ProjectRow.id).where(ProjectRow.state == "closing")))


async def close_projects(closing: ProjectClosing) -> int:
    """The worker's retry of closings left halfway (roadmap 7.2)."""
    closed = 0
    for project_id in await closing.pending():
        try:
            closed += await closing.finish(project_id)
        except Exception as error:
            await closing.db.rollback()
            log.error("project not closed", extra={"error_type": type(error).__name__})
    return closed
