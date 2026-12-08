"""Service sessions (INFRA plan 5.10, roadmap 9): a registered service opens a session from an image
the admin registered for it, and talks to it only through this API.

- A service has options in order of preference, each with the GPUs and cores it needs. Opening
  takes the first whose GPUs are free now; an option with no GPUs always fits and waits in the
  queue for its cores, with Slurm's expected start told to the client.
- Opening submits one job to partition `svc`, class `normal`, as the services' Slurm user under
  the client's account, with the period asked as its time limit. The port comes from the node's
  services range; the database keeps it unique among sessions not ended.
- The worker follows each job: `queued` while Slurm holds it, `starting` once it runs, `running`
  once its health path answers. A session with no relayed call for the image's idle minutes is
  ended (its cores go back to people); so is one whose service never comes up.
- Every change of state reaches the client as the webhook `service.state_changed`.

The relay goes to the node and the port stored for the session, never anywhere a request names."""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, text, update

from app.core.errors import (
    InvalidRequest,
    LimitExceeded,
    NotFound,
    PlatformUnavailable,
    ServiceNotReady,
    ServiceUnreachable,
)
from app.core.logging import get_logger
from app.infrastructure.database.models import ClientRow, ServiceImageRow, ServiceSessionRow
from app.integrations.service_relay import RelayFailed, RelayReply, ServiceRelay
from app.integrations.slurm.port import JobSpec, Slurm, SlurmError
from app.services.audit import Actor, AuditService
from app.services.webhooks import enqueue

log = get_logger(__name__)
PORTS = range(21000, 22000)
OPEN = ("queued", "starting", "running")
# A model of ~80 GB takes minutes to load; a service still not answering after this is ended.
START_GRACE = timedelta(minutes=30)
# Relayed calls move the idle clock; writing it once a minute is enough for minutes of idleness.
TOUCH_EVERY = timedelta(seconds=60)
# How a job that ended on its own is told to the client; any other end of the job is "failed".
ENDED = {"TIMEOUT": "period", "CANCELLED": "admin"}


class ServiceSessions:
    def __init__(self, db, slurm: Slurm, relay: ServiceRelay, audit: AuditService, slurm_user: str) -> None:
        self.db = db
        self.slurm = slurm
        self.relay = relay
        self.audit = audit
        self.slurm_user = slurm_user

    async def open(
        self, client: ClientRow, service: str, minutes: int
    ) -> tuple[ServiceSessionRow, ServiceImageRow]:
        options = list(
            await self.db.scalars(
                select(ServiceImageRow)
                .where(
                    ServiceImageRow.client_id == client.id,
                    ServiceImageRow.name == service,
                    ServiceImageRow.state == "active",
                )
                .order_by(ServiceImageRow.preference)
            )
        )
        if not options:
            raise NotFound("Serviço não cadastrado para este cliente.")
        client_id, account = client.id, client.slurm_account

        # Ports and GPUs are chosen under one lock: two openings never count the same GPU free.
        await self.db.execute(text("SELECT pg_advisory_xact_lock(hashtext('service_sessions.port'))"))
        free_gpus = await self._free_gpus() if any(option.gpus for option in options) else 0
        image = next((option for option in options if option.gpus <= free_gpus), None)
        if image is None:
            raise PlatformUnavailable("Nenhuma opção deste serviço tem recurso livre agora.")
        if not 1 <= minutes <= image.max_minutes:
            raise LimitExceeded(minutes=[1, image.max_minutes])
        image_id, image_digest, models = image.id, image.digest, list(image.models)
        gpus, cpus = image.gpus, image.cpus

        # One port per open session; the unique index holds it as well.
        used = set(
            await self.db.scalars(select(ServiceSessionRow.port).where(ServiceSessionRow.state != "ended"))
        )
        port = next((p for p in PORTS if p not in used), None)
        if port is None:
            raise PlatformUnavailable("Não há porta livre para mais sessões de serviço agora.")
        row = ServiceSessionRow(
            client_id=client_id,
            image_id=image_id,
            state="queued",
            gpus=gpus,
            cpus=cpus,
            minutes=minutes,
            port=port,
        )
        self.db.add(row)
        await self.db.flush()
        session_id = row.id
        environment = {
            "SERVICE_ID": str(session_id),
            "SERVICE_IMAGE": image_digest,
            "SERVICE_PORT": str(port),
            "SERVICE_GPUS": str(gpus),
        }
        if models:
            environment["SERVICE_MODELS"] = " ".join(models)
        job = JobSpec(
            name=f"svc-{session_id.hex[:12]}",
            script="#!/bin/bash\nexec /usr/local/libexec/exec/service-run.sh",
            partition="svc",
            qos="normal",
            account=account,
            cpus=cpus,
            gpus=gpus,
            time_limit_minutes=minutes,
            working_directory="/tmp",  # noqa: S108  (the job's cwd on the node)
            # What a service prints may carry what it was asked: the platform keeps none of it.
            standard_output="/dev/null",
            environment=environment,
        )
        try:
            job_id = await self.slurm.submit(job, self.slurm_user)
        except SlurmError as error:
            await self.db.rollback()
            log.error("service session not submitted", extra={"error_type": type(error).__name__})
            raise PlatformUnavailable("A fila não aceitou a sessão agora; tente de novo.") from None
        await self.db.execute(
            update(ServiceSessionRow).where(ServiceSessionRow.id == session_id).values(slurm_job_id=job_id)
        )
        await self.audit.record(
            Actor("client", client_id),
            "service.opened",
            target_kind="service_session",
            target_ref=str(session_id),
            details={"image": image_digest, "gpus": gpus, "cpus": cpus, "minutes": minutes},
        )
        await self.db.commit()
        return await self.get(client, session_id)

    async def _free_gpus(self) -> int:
        """GPUs Slurm has free, less those our own sessions still wait for (Slurm counts a job's
        GPUs only once it runs). A node Slurm cannot tell about has none on offer."""
        try:
            free = await self.slurm.free_gpus("svc")
        except SlurmError as error:
            log.warning("free gpus not read", extra={"error_type": type(error).__name__})
            return 0
        waiting = await self.db.scalar(
            select(func.coalesce(func.sum(ServiceSessionRow.gpus), 0)).where(
                ServiceSessionRow.state == "queued"
            )
        )
        return max(free - int(waiting or 0), 0)

    async def get(
        self, client: ClientRow, session_id: uuid.UUID
    ) -> tuple[ServiceSessionRow, ServiceImageRow]:
        found = (
            await self.db.execute(
                select(ServiceSessionRow, ServiceImageRow)
                .join(ServiceImageRow, ServiceImageRow.id == ServiceSessionRow.image_id)
                .where(ServiceSessionRow.id == session_id, ServiceSessionRow.client_id == client.id)
                .execution_options(populate_existing=True)
            )
        ).first()
        if found is None:
            raise NotFound()
        return found[0], found[1]

    async def end(self, actor: Actor, client: ClientRow, session_id: uuid.UUID) -> None:
        """The client is done: its job is cancelled and the cores go back."""
        session, _ = await self.get(client, session_id)
        if session.state == "ended":
            return
        await self._end(session, "client", datetime.now(UTC), cancel=True)
        await self.audit.record(
            actor, "service.ended", target_kind="service_session", target_ref=str(session_id)
        )
        await self.db.commit()

    async def end_by_admin(self, actor: Actor, session_id: uuid.UUID) -> None:
        """The admin takes the cores back: the job is cancelled and the service told (`admin`)."""
        session = await self.db.scalar(
            select(ServiceSessionRow)
            .where(ServiceSessionRow.id == session_id)
            .execution_options(populate_existing=True)
        )
        if session is None:
            raise NotFound()
        if session.state == "ended":
            return
        await self._end(session, "admin", datetime.now(UTC), cancel=True)
        await self.audit.record(
            actor, "service.ended", target_kind="service_session", target_ref=str(session_id)
        )
        await self.db.commit()

    async def forward(
        self,
        client: ClientRow,
        session_id: uuid.UUID,
        method: str,
        path: str,
        query: str,
        headers: list[tuple[str, str]],
        body: bytes,
        now: datetime | None = None,
    ) -> RelayReply:
        session, _ = await self.get(client, session_id)
        if session.state != "running":
            raise ServiceNotReady("A sessão ainda não está pronta ou já terminou.", state=session.state)
        port = session.port
        await self.touch(session_id, now)
        await self.db.commit()
        try:
            return await self.relay.send(port, method, path, query, headers, body)
        except RelayFailed:
            raise ServiceUnreachable() from None

    async def touch(self, session_id: uuid.UUID, now: datetime | None = None) -> None:
        """A relayed call happened: the idle clock starts again (at most one write a minute)."""
        now = now or datetime.now(UTC)
        await self.db.execute(
            update(ServiceSessionRow)
            .where(
                ServiceSessionRow.id == session_id,
                ServiceSessionRow.state == "running",
                (ServiceSessionRow.last_activity_at.is_(None))
                | (ServiceSessionRow.last_activity_at < now - TOUCH_EVERY),
            )
            .values(last_activity_at=now)
        )

    async def follow(self, now: datetime | None = None) -> int:
        """The worker, every round: each open session by its job and its health. Returns how many
        changed."""
        now = now or datetime.now(UTC)
        changed = 0
        rows = await self.db.execute(
            select(ServiceSessionRow, ServiceImageRow)
            .join(ServiceImageRow, ServiceImageRow.id == ServiceSessionRow.image_id)
            .where(ServiceSessionRow.state.in_(OPEN))
            .execution_options(populate_existing=True)
        )
        for session, image in list(rows.tuples().all()):
            try:
                changed += await self._follow(session, image, now)
            except SlurmError as error:
                log.warning("service session not followed", extra={"error_type": type(error).__name__})
        await self.db.commit()
        return changed

    async def _follow(self, session: ServiceSessionRow, image: ServiceImageRow, now: datetime) -> bool:
        job = (
            await self.slurm.get_job(session.slurm_job_id, self.slurm_user) if session.slurm_job_id else None
        )
        if job is None or job.state not in ("PENDING", "RUNNING"):
            # Ended on the node: its period, a cancel not made here (the admin), or the service
            # stopping on its own. A cancel made here ended the session already.
            reason = ENDED.get(job.state, "failed") if job is not None else "failed"
            await self._end(session, reason, now, cancel=False)
            return True
        if job.state == "PENDING":
            # When Slurm expects to start it: a full day can hold it for hours.
            if job.start_time != session.expected_start_at:
                await self.db.execute(
                    update(ServiceSessionRow)
                    .where(ServiceSessionRow.id == session.id)
                    .values(expected_start_at=job.start_time)
                )
            return False
        if session.state == "queued":
            await self._set(session, now, state="starting", started_at=job.start_time or now)
            return True
        if session.state == "starting":
            if await self.relay.healthy(session.port, image.health_route):
                await self._set(session, now, state="running", ready_at=now, last_activity_at=now)
                return True
            if now - (session.started_at or now) > START_GRACE:
                await self._end(session, "failed", now, cancel=True)
                return True
            return False
        idle_since = session.last_activity_at or session.ready_at or now
        if now - idle_since >= timedelta(minutes=image.idle_minutes):
            await self._end(session, "idle", now, cancel=True)
            return True
        return False

    async def _set(self, session: ServiceSessionRow, now: datetime, **values) -> None:
        await self.db.execute(
            update(ServiceSessionRow).where(ServiceSessionRow.id == session.id).values(**values)
        )
        await self._announce(session, values["state"], None, now)

    async def _end(self, session: ServiceSessionRow, reason: str, now: datetime, cancel: bool) -> None:
        if cancel and session.slurm_job_id:
            await self.slurm.cancel(session.slurm_job_id, self.slurm_user)
        await self.db.execute(
            update(ServiceSessionRow)
            .where(ServiceSessionRow.id == session.id, ServiceSessionRow.state != "ended")
            .values(state="ended", end_reason=reason, ended_at=now)
        )
        await self._announce(session, "ended", reason, now)

    async def _announce(
        self, session: ServiceSessionRow, state: str, reason: str | None, now: datetime
    ) -> None:
        client = await self.db.scalar(select(ClientRow).where(ClientRow.id == session.client_id))
        data = {"service_id": str(session.id), "state": state, "reason": reason, "at": now.isoformat()}
        await enqueue(
            self.db, session.client_id, client.callback_url if client else None, "service.state_changed", data
        )


class AdminServiceImages:
    """The admin registers which images a client may open, pinned by digest, orders them, changes
    them and retires them. Only active options are listed: a retired one stays for the sessions
    that ran on it."""

    def __init__(self, db, audit: AuditService) -> None:
        self.db = db
        self.audit = audit

    async def list(self, client_id: uuid.UUID) -> list[ServiceImageRow]:
        return list(
            await self.db.scalars(
                select(ServiceImageRow)
                .where(ServiceImageRow.client_id == client_id, ServiceImageRow.state == "active")
                .order_by(ServiceImageRow.name, ServiceImageRow.preference)
            )
        )

    async def register(self, actor: Actor, client_id: uuid.UUID, values: dict) -> ServiceImageRow:
        if await self.db.scalar(select(ClientRow.id).where(ClientRow.id == client_id)) is None:
            raise NotFound()
        values = dict(values)
        model = values.pop("model", None)
        digest = values["image_ref"].rsplit("@sha256:", 1)[1]
        # A new option goes last: the admin moves it up if it should be tried first.
        last = await self.db.scalar(
            select(func.coalesce(func.max(ServiceImageRow.preference), 0)).where(
                ServiceImageRow.client_id == client_id,
                ServiceImageRow.name == values["name"],
                ServiceImageRow.state == "active",
            )
        )
        row = ServiceImageRow(
            client_id=client_id, digest=digest, models=[model] if model else [], preference=last + 1, **values
        )
        self.db.add(row)
        await self.db.flush()
        image_id = row.id
        await self.audit.record(
            actor,
            "service.image_registered",
            target_kind="client",
            target_ref=str(client_id),
            details={"image": digest, "gpus": values["gpus"], "cpus": values["cpus"]},
        )
        await self.db.commit()
        return await self._get(image_id)

    async def change(self, actor: Actor, image_id: uuid.UUID, values: dict) -> ServiceImageRow:
        image = await self._get(image_id)
        if image.state == "retired":
            raise NotFound()
        values = dict(values)
        if "model" in values:
            model = values.pop("model")
            values["models"] = [model] if model else []
        if values.get("image_ref"):
            values["digest"] = values["image_ref"].rsplit("@sha256:", 1)[1]
        values = {key: value for key, value in values.items() if value is not None or key == "models"}
        if values:
            client_id = image.client_id
            await self.db.execute(
                update(ServiceImageRow).where(ServiceImageRow.id == image_id).values(**values)
            )
            await self.audit.record(
                actor,
                "service.image_changed",
                target_kind="client",
                target_ref=str(client_id),
                details={key: value for key, value in values.items() if key in ("digest", "gpus", "cpus")},
            )
            await self.db.commit()
        return await self._get(image_id)

    async def reorder(self, actor: Actor, client_id: uuid.UUID, name: str, ids: list[uuid.UUID]) -> None:
        """`ids` are every active option of the service, in the order they are tried."""
        active = set(
            await self.db.scalars(
                select(ServiceImageRow.id).where(
                    ServiceImageRow.client_id == client_id,
                    ServiceImageRow.name == name,
                    ServiceImageRow.state == "active",
                )
            )
        )
        if not active:
            raise NotFound()
        if len(ids) != len(set(ids)) or set(ids) != active:
            raise InvalidRequest("A ordem precisa ter cada opção ativa do serviço uma vez.")
        # Two steps: the unique (service, preference) index never sees two options in one place.
        await self.db.execute(
            update(ServiceImageRow)
            .where(ServiceImageRow.id.in_(ids))
            .values(preference=ServiceImageRow.preference + 1000)
        )
        for place, image_id in enumerate(ids, start=1):
            await self.db.execute(
                update(ServiceImageRow).where(ServiceImageRow.id == image_id).values(preference=place)
            )
        await self.audit.record(
            actor, "service.options_reordered", target_kind="client", target_ref=str(client_id)
        )
        await self.db.commit()

    async def retire(self, actor: Actor, image_id: uuid.UUID) -> None:
        image = await self.db.scalar(select(ServiceImageRow).where(ServiceImageRow.id == image_id))
        if image is None:
            raise NotFound()
        if image.state == "retired":
            return
        client_id, digest = image.client_id, image.digest
        await self.db.execute(
            update(ServiceImageRow).where(ServiceImageRow.id == image_id).values(state="retired")
        )
        await self.audit.record(
            actor,
            "service.image_retired",
            target_kind="client",
            target_ref=str(client_id),
            details={"image": digest},
        )
        await self.db.commit()

    async def _get(self, image_id: uuid.UUID) -> ServiceImageRow:
        image = await self.db.scalar(
            select(ServiceImageRow)
            .where(ServiceImageRow.id == image_id)
            .execution_options(populate_existing=True)
        )
        if image is None:
            raise NotFound()
        return image
