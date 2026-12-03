"""Projects made in the platform (decided 2026-12-03): anyone with access to the Servidor creates
projects, up to admin_settings project.max_per_person, and brings others in by e-mail invitation.
Projects have no owner: every member invites, revokes, closes and may leave. The admin sees every
project, closes it and removes members.

authentik keeps only a mirror of each project, the group exec-proj-<slug> with its members, which
the node's sssd reads (the folder's group, the person's groups in Slurm jobs). The API writes it
here and the worker's reconcile_projects puts it back if it drifts, with the Slurm account
proj-<slug>. A change reaches authentik before it is committed here: if authentik refuses, nothing
changed.

Invitations go to an e-mail or to a username, and are used once:
- to an e-mail: a random token (256 bits) of which only the sha256 is kept, shown once as a link to
  whoever invited and sent to the e-mail; accepted through the link by the signed-in account with
  that e-mail, within INVITE_DAYS (the e-mail may take a while to be read);
- to a username (someone may have no e-mail): no link; the person sees it in the platform and
  accepts or declines it, within USER_INVITE_DAYS, after which it is gone.
Open invitations to a person, by username or by their e-mail, are their inbox (GET /v1/invitations).
Any can be revoked by a member. Every outcome is audited, never the e-mail or the username."""

import hashlib
import re
import secrets
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.core.errors import (
    Forbidden,
    InvalidRequest,
    InvitationInvalid,
    InvitationOtherEmail,
    NotFound,
    PlatformUnavailable,
    ProjectInUse,
    ProjectLimitReached,
)
from app.core.logging import get_logger
from app.core.principal import PROJECT_GROUP_PREFIX, Person
from app.domain.session_state import LIVE
from app.infrastructure.database.models import PersonRow, ProjectInvitationRow, ProjectRow, SessionRow
from app.integrations.authentik.port import Authentik, AuthentikError
from app.integrations.slurm.port import Slurm, SlurmError
from app.repositories.invitations import InvitationRepository
from app.repositories.people import PeopleRepository
from app.repositories.projects import ProjectRepository
from app.repositories.settings import SettingsRepository
from app.services.audit import Actor, AuditService
from app.services.members import IdNumbering
from app.services.notifications import Notifier

log = get_logger(__name__)

INVITE_DAYS = 7
USER_INVITE_DAYS = 2
# Per person and day, and pending per project: enough for a team, too few to spam anyone.
INVITES_PER_DAY = 20
PENDING_PER_PROJECT = 20
_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")
_USERNAME = re.compile(r"^[\w.@+-]{1,150}$")
_NAME_MAX = 80


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def slug_of(name: str) -> str:
    """The folder and group name a project's name gives: lower ASCII, digits and dashes."""
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-")[:40].strip("-")
    return slug if len(slug) >= 2 else "projeto"


@dataclass(frozen=True)
class Invitation:
    id: uuid.UUID
    email: str | None
    username: str | None
    invited_by: str | None
    created_at: datetime
    expires_at: datetime


@dataclass(frozen=True)
class Received:
    """An open invitation in its person's inbox."""

    id: uuid.UUID
    project: str
    invited_by: str | None
    expires_at: datetime


@dataclass(frozen=True)
class Preview:
    project: str
    invited_by: str | None
    members: int
    expires_at: datetime


class ProjectService:
    def __init__(
        self,
        projects: ProjectRepository,
        people: PeopleRepository,
        invitations: InvitationRepository,
        settings: SettingsRepository,
        audit: AuditService,
        notifier: Notifier,
        authentik: Authentik,
        slurm: Slurm,
        numbering: IdNumbering,
        web_url: str,
    ) -> None:
        self.projects = projects
        self.people = people
        self.invitations = invitations
        self.settings = settings
        self.audit = audit
        self.notifier = notifier
        self.authentik = authentik
        self.slurm = slurm
        self.numbering = numbering
        self.web_url = web_url.rstrip("/")
        self.db = projects.db

    # --- people -----------------------------------------------------------------------------

    async def _person(self, person: Person) -> PersonRow:
        """The person's row, made or completed from authentik: their uid is what owns files on
        the node, and their authentik pk what goes into a mirror group."""
        row = await self.people.by_username(person.username)
        if row is not None and row.authentik_pk is not None:
            return row
        try:
            user = await self.authentik.user(person.username)
        except AuthentikError:
            raise PlatformUnavailable("O cadastro de contas não respondeu agora; tente de novo.") from None
        if user is None or not user.is_active:
            raise Forbidden("Sua conta não foi encontrada no cadastro de contas.")
        await self.people.upsert(
            username=user.username,
            display_name=user.name or person.display_name,
            email=user.email or person.email,
            uid=self.numbering.uid(user),
            gid=self.numbering.person_gid(user),
            authentik_pk=user.pk,
        )
        row = await self.people.by_username(person.username)
        await self.db.refresh(row)
        return row

    async def _room_for(self, row: PersonRow) -> None:
        limit = (await self.settings.all())["project.max_per_person"]
        if await self.projects.membership_count(row.id) >= limit:
            raise ProjectLimitReached(
                f"Você já está em {limit} projeto(s), o máximo. Saia de um ou encerre um para continuar.",
                limit=limit,
            )

    async def _live_session(self, project_id: uuid.UUID, person_id: uuid.UUID) -> bool:
        return bool(
            await self.db.scalar(
                select(func.count()).where(
                    SessionRow.project_id == project_id,
                    SessionRow.person_id == person_id,
                    SessionRow.state.in_([s.value for s in LIVE]),
                )
            )
        )

    async def _sync_slurm(self, slug: str, project_id: uuid.UUID) -> None:
        """The project's Slurm account with exactly its members; reconcile_projects retries."""
        members = {m.username for m in await self.projects.members(project_id)}
        try:
            await self.slurm.ensure_account(f"proj-{slug}", slug)
            await self.slurm.set_account_users(f"proj-{slug}", members)
        except SlurmError as error:
            log.warning("slurm account not synced", extra={"project": slug, "error": str(error)})

    async def _set_kind(self, project_id: uuid.UUID) -> None:
        count = len(await self.projects.members(project_id))
        await self.projects.update(project_id, kind="individual" if count <= 1 else "team")

    # --- creating ---------------------------------------------------------------------------

    async def create(self, person: Person, name: str, now: datetime | None = None) -> ProjectRow:
        now = now or datetime.now(UTC)
        name = " ".join(name.split())
        if not 2 <= len(name) <= _NAME_MAX:
            raise InvalidRequest(f"O nome precisa de 2 a {_NAME_MAX} caracteres.", fields={"name": "length"})
        row = await self._person(person)
        person_id, authentik_pk = row.id, row.authentik_pk
        await self._room_for(row)
        base = slug_of(name)
        slug, n = base, 1
        while await self.projects.slug_in_use(slug):
            n += 1
            slug = f"{base[: 40 - len(str(n)) - 1]}-{n}"
        limits = await self.settings.all()
        try:
            group = await self.authentik.create_group(f"{PROJECT_GROUP_PREFIX}{slug}", {"name": name})
        except AuthentikError:
            raise PlatformUnavailable(
                "O cadastro de contas não aceitou o projeto agora; tente de novo."
            ) from None
        try:
            await self.authentik.add_user(group.pk, authentik_pk)
            project_id = await self.projects.create(
                slug=slug,
                name=name,
                kind="individual",
                gid=self.numbering.group_gid(group),
                quota_bytes=limits["project.default_quota_bytes"],
                expires_at=now + timedelta(days=limits["retention.days"]),
                authentik_group=group.pk,
            )
            await self.projects.add_member(project_id, person_id, now)
            await self.audit.record(
                Actor("person", person_id),
                "project.created",
                project_id=project_id,
                target_kind="project",
                target_ref=slug,
            )
            await self.db.commit()
        except (AuthentikError, IntegrityError) as error:
            await self.db.rollback()
            await self._drop_group(group.pk)
            if isinstance(error, IntegrityError):
                raise InvalidRequest("Esse nome acabou de ser usado; tente de novo.") from None
            raise PlatformUnavailable(
                "O cadastro de contas não aceitou o projeto agora; tente de novo."
            ) from None
        await self._sync_slurm(slug, project_id)
        return await self.projects.active_by_slug(slug)

    async def _drop_group(self, group_pk: str) -> None:
        try:
            await self.authentik.delete_group(group_pk)
        except AuthentikError:
            log.error("mirror group left behind", extra={"group": group_pk})

    # --- invitations ------------------------------------------------------------------------

    async def invite(
        self,
        person: Person,
        project: ProjectRow,
        email: str | None = None,
        username: str | None = None,
        now: datetime | None = None,
    ) -> tuple[Invitation, str | None]:
        """A new invitation, to an e-mail (with its link, shown only now) or to a username."""
        now = now or datetime.now(UTC)
        if (email is None) == (username is None):
            raise InvalidRequest("Convide por e-mail ou por usuário.", fields={"email": "invalid"})
        field = "email" if email is not None else "username"
        row = await self._person(person)
        project_id, slug, name = project.id, project.slug, project.name
        members = await self.projects.members(project_id)
        if email is not None:
            if not self.web_url.startswith("https://"):
                raise PlatformUnavailable(
                    "Os convites por e-mail ainda não estão configurados na plataforma."
                )
            email = email.strip().lower()
            if not _EMAIL.match(email) or len(email) > 254:
                raise InvalidRequest("Informe um e-mail válido.", fields={field: "invalid"})
            member = any((m.email or "").lower() == email for m in members)
        else:
            username = username.strip()
            if not _USERNAME.match(username):
                raise InvalidRequest("Informe um usuário válido.", fields={field: "invalid"})
            member = any(m.username == username for m in members)
        if member:
            raise InvalidRequest("Essa pessoa já está no projeto.", fields={field: "member"})
        if await self.invitations.pending_for(project_id, now, email=email, username=username):
            raise InvalidRequest(
                "Já há um convite pendente para essa pessoa. Cancele-o para enviar outro.",
                fields={field: "pending"},
            )
        if len(await self.invitations.pending(project_id, now)) >= PENDING_PER_PROJECT:
            raise InvalidRequest(
                f"O projeto já tem {PENDING_PER_PROJECT} convites pendentes.", fields={field: "too_many"}
            )
        if await self.invitations.sent_since(row.id, now - timedelta(days=1)) >= INVITES_PER_DAY:
            raise InvalidRequest(
                f"Limite de {INVITES_PER_DAY} convites por dia atingido; tente amanhã.",
                fields={field: "daily_limit"},
            )
        if username is not None:
            try:
                user = await self.authentik.user(username)
            except AuthentikError:
                raise PlatformUnavailable(
                    "O cadastro de contas não respondeu agora; tente de novo."
                ) from None
            if user is None or not user.is_active:
                raise InvalidRequest("Não há conta com esse usuário.", fields={field: "unknown"})
        token = secrets.token_urlsafe(32) if email is not None else None
        days = INVITE_DAYS if email is not None else USER_INVITE_DAYS
        created = await self.invitations.create(
            project_id,
            row.id,
            now + timedelta(days=days),
            email=email,
            username=username,
            token_hash=token_hash(token) if token else None,
        )
        await self.audit.record(
            Actor("person", row.id),
            "project.invited",
            project_id=project_id,
            target_kind="invitation",
            target_ref=str(created.id),
            details={"to": field},
        )
        by = row.display_name or row.username
        if username is not None:
            await self.notifier.event(
                {"person": username}, "invitation.received", {"project": name, "by": by}
            )
        await self.db.commit()
        link = None
        if token:
            link = f"{self.web_url}/convite#{token}"
            await self.notifier.email(email, "project_invite", project=name, by=by, link=link, days=days)
        log.info("invitation sent", extra={"project": slug, "to": field})
        return _invitation(created, by), link

    async def inbox(self, person: Person, now: datetime | None = None) -> list[Received]:
        now = now or datetime.now(UTC)
        email = (person.email or "").strip().lower() or None
        return [
            Received(
                id=invitation.id,
                project=project.name,
                invited_by=(by.display_name or by.username) if by else None,
                expires_at=invitation.expires_at,
            )
            for invitation, project, by in await self.invitations.inbox(person.username, email, now)
        ]

    async def pending(self, project: ProjectRow, now: datetime | None = None) -> list[Invitation]:
        now = now or datetime.now(UTC)
        return [
            _invitation(invitation, (by.display_name or by.username) if by else None)
            for invitation, by in await self.invitations.pending(project.id, now)
        ]

    async def revoke(self, person: Person, project: ProjectRow, invitation_id: uuid.UUID) -> None:
        now = datetime.now(UTC)
        row = await self.people.by_username(person.username)
        if not await self.invitations.revoke(project.id, invitation_id, now):
            raise NotFound()
        await self.audit.record(
            Actor("person", row.id if row else None),
            "project.invite_revoked",
            project_id=project.id,
            target_kind="invitation",
            target_ref=str(invitation_id),
        )
        await self.db.commit()

    @staticmethod
    def _check(person: Person, found, now: datetime):
        """An open invitation of an active project, addressed to this person; else why not."""
        if found is None:
            raise InvitationInvalid("Convite inválido, usado ou vencido.")
        invitation, project, by = found
        if (
            invitation.accepted_at is not None
            or invitation.declined_at is not None
            or invitation.revoked_at is not None
            or invitation.expires_at <= now
            or project.state != "active"
        ):
            raise InvitationInvalid("Convite inválido, usado ou vencido.")
        if invitation.username is not None:
            if invitation.username != person.username:
                raise InvitationInvalid("Convite inválido, usado ou vencido.")
        elif (person.email or "").strip().lower() != invitation.email:
            raise InvitationOtherEmail(
                "Este convite foi enviado para outro e-mail. Entre com a conta desse e-mail."
            )
        return invitation, project, by

    async def _usable(self, person: Person, token: str, now: datetime):
        return self._check(person, await self.invitations.by_hash(token_hash(token)) if token else None, now)

    async def respond(
        self, person: Person, invitation_id: uuid.UUID, accept: bool, now: datetime | None = None
    ) -> ProjectRow | None:
        """An invitation in the person's inbox, accepted (the project) or declined (None)."""
        now = now or datetime.now(UTC)
        invitation, project, _ = self._check(person, await self.invitations.by_id(invitation_id), now)
        if accept:
            return await self._join(person, invitation, project, now)
        project_id, row = project.id, await self.people.by_username(person.username)
        await self.invitations.decline(invitation_id, now)
        await self.audit.record(
            Actor("person", row.id if row else None),
            "project.invite_declined",
            project_id=project_id,
            target_kind="invitation",
            target_ref=str(invitation_id),
        )
        await self.db.commit()
        return None

    async def preview(self, person: Person, token: str, now: datetime | None = None) -> Preview:
        now = now or datetime.now(UTC)
        invitation, project, by = await self._usable(person, token, now)
        preview = Preview(
            project=project.name,
            invited_by=(by.display_name or by.username) if by else None,
            members=len(await self.projects.members(project.id)),
            expires_at=invitation.expires_at,
        )
        # Releases the invitation's row lock (by_hash reads it FOR UPDATE).
        await self.db.rollback()
        return preview

    async def accept(self, person: Person, token: str, now: datetime | None = None) -> ProjectRow:
        now = now or datetime.now(UTC)
        invitation, project, _ = await self._usable(person, token, now)
        return await self._join(person, invitation, project, now)

    async def _join(self, person: Person, invitation, project: ProjectRow, now: datetime) -> ProjectRow:
        invitation_id, project_id, slug, group_pk = (
            invitation.id,
            project.id,
            project.slug,
            project.authentik_group,
        )
        if slug in person.project_slugs:
            raise InvalidRequest("Você já está neste projeto.")
        row = await self._person(person)
        person_id, authentik_pk = row.id, row.authentik_pk
        await self._room_for(row)
        await self.projects.add_member(project_id, person_id, now)
        await self.invitations.accept(invitation_id, person_id, now)
        await self._set_kind(project_id)
        await self.audit.record(
            Actor("person", person_id),
            "project.joined",
            project_id=project_id,
            target_kind="invitation",
            target_ref=str(invitation_id),
        )
        await self.notifier.event({"project": slug}, "project.members_changed", {"project": slug})
        if group_pk:
            try:
                await self.authentik.add_user(group_pk, authentik_pk)
            except AuthentikError:
                await self.db.rollback()
                raise PlatformUnavailable(
                    "O cadastro de contas não respondeu agora; tente de novo."
                ) from None
        await self.db.commit()
        await self._sync_slurm(slug, project_id)
        return await self.projects.active_by_slug(slug)

    # --- leaving and removing -----------------------------------------------------------------

    async def leave(self, person: Person, project: ProjectRow) -> None:
        row = await self.people.by_username(person.username)
        if row is None:
            raise NotFound()
        await self._remove(project, row, Actor("person", row.id), "project.left", by_admin=False)

    async def remove_member(self, admin: Person, slug: str, username: str) -> None:
        project = await self.projects.active_by_slug(slug)
        row = await self.people.by_username(username)
        if (
            project is None
            or row is None
            or row.id not in {m.id for m in await self.projects.members(project.id)}
        ):
            raise NotFound()
        admin_row = await self.people.by_username(admin.username)
        await self._remove(
            project,
            row,
            Actor("admin", admin_row.id if admin_row else None),
            "project.member_removed",
            by_admin=True,
        )

    async def _remove(
        self, project: ProjectRow, row: PersonRow, actor: Actor, action: str, by_admin: bool
    ) -> None:
        project_id, slug, group_pk = project.id, project.slug, project.authentik_group
        person_id, authentik_pk = row.id, row.authentik_pk
        if len(await self.projects.members(project_id)) <= 1:
            raise InvalidRequest(
                "É o único membro do projeto: encerre o projeto em vez disso."
                if by_admin
                else "Você é o único membro: encerre o projeto em vez de sair."
            )
        if await self._live_session(project_id, person_id):
            raise ProjectInUse(
                "Essa pessoa tem sessão aberta, na fila ou marcada no projeto; encerre-a antes."
                if by_admin
                else "Você tem sessão aberta, na fila ou marcada neste projeto; encerre-a antes."
            )
        await self.projects.remove_member(project_id, person_id)
        await self._set_kind(project_id)
        await self.audit.record(actor, action, project_id=project_id, target_kind="project", target_ref=slug)
        await self.notifier.event({"project": slug}, "project.members_changed", {"project": slug})
        if group_pk and authentik_pk is not None:
            try:
                await self.authentik.remove_user(group_pk, authentik_pk)
            except AuthentikError:
                await self.db.rollback()
                raise PlatformUnavailable(
                    "O cadastro de contas não respondeu agora; tente de novo."
                ) from None
        await self.db.commit()
        await self._sync_slurm(slug, project_id)


def _invitation(row: ProjectInvitationRow, by: str | None) -> Invitation:
    return Invitation(
        id=row.id,
        email=row.email,
        username=row.username,
        invited_by=by,
        created_at=row.created_at,
        expires_at=row.expires_at,
    )
