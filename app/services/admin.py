"""The admin's server view and actions (roadmap 6.1): occupancy, the full queue, pause, and acting
on anyone's session or job. Metadata only; every action is audited as the admin."""

import uuid
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta

from app.core.errors import InvalidRequest, NotFound, PlatformUnavailable
from app.core.logging import get_logger
from app.core.principal import Person
from app.domain.schemas.admin import (
    AdminQueue,
    ClassLimit,
    ClassUse,
    Hold,
    NodeView,
    QueueEntry,
    Server,
    ServiceQueueEntry,
)
from app.domain.settings import EDITABLE, InvalidSetting, merged
from app.integrations.slurm.port import SlurmError
from app.repositories.service_sessions import ServiceSessionRepository
from app.services.audit import Actor
from app.services.availability import HOLDING, SESSION_PARTITION
from app.services.node import session_node
from app.services.sessions import SessionService

log = get_logger(__name__)
# The partitions whose nodes run sessions: pausing drains them.
SESSION_PARTITIONS = ("ide", "ide-net")
JOB_CLASSES = ("alta", "normal", "fundo")


class AdminService:
    def __init__(self, sessions: SessionService) -> None:
        self.sessions = sessions
        self.slurm = sessions.slurm
        self.settings = sessions.settings
        self.services = ServiceSessionRepository(sessions.sessions.db)

    async def actor(self, admin: Person) -> Actor:
        row = await self.sessions.people.by_username(admin.username)
        return Actor("admin", row.id if row else None)

    async def _slurm(self, call):
        try:
            return await call
        except SlurmError as error:
            log.warning("admin: slurm refused", extra={"error": str(error)})
            raise PlatformUnavailable("A fila não respondeu agora; tente de novo.") from None

    async def server(self, now: datetime | None = None) -> Server:
        now = now or datetime.now(UTC)
        total = (await self._slurm(self.slurm.partition_size(SESSION_PARTITION))).cpus
        jobs = await self._slurm(self.slurm.list_jobs())
        reservations = await self._slurm(self.slurm.reservations())
        cpus, count = defaultdict(int), Counter()
        for job in jobs:
            if job.state in HOLDING:
                cpus[job.qos or "normal"] += job.cpus or 0
                count[job.qos or "normal"] += 1
        day_end = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        states = Counter(session.state for session, _, _ in await self.sessions.sessions.live())
        return Server(
            paused=bool((await self.settings.all()).get("server.paused")),
            cpus_total=total,
            cpus_used=sum(cpus.values()),
            by_class=[ClassUse(job_class=name, cpus=cpus[name], jobs=count[name]) for name in sorted(cpus)],
            reservations_today=[
                Hold(start=r.start, end=r.end, cpus=r.cpus)
                for r in reservations
                if r.end > now and r.start < day_end
            ],
            sessions_by_state=dict(states),
            services_by_state=await self.services.by_state(),
        )

    async def queue(self, now: datetime | None = None) -> AdminQueue:
        now = now or datetime.now(UTC)
        jobs = {job.job_id: job for job in await self._slurm(self.slurm.list_jobs())}
        reservations = await self._slurm(self.slurm.reservations())
        entries = []
        for session, project, person in await self.sessions.sessions.live():
            job = jobs.get(session.slurm_job_id) if session.slurm_job_id else None
            entries.append(
                QueueEntry(
                    session_id=session.id,
                    person=person.username,
                    project=project.slug,
                    job_class=job.qos if job else None,
                    ide=session.ide,
                    cpus=session.cpus,
                    memory_mb=session.memory_mb,
                    state=session.state,
                    mode=session.mode,
                    expected_start=session.expected_start,
                    ends_at=session.ends_at,
                    slurm_job_id=session.slurm_job_id,
                )
            )
        services = [
            ServiceQueueEntry(
                id=session.id,
                client=client,
                service=image.name,
                state=session.state,
                gpus=session.gpus,
                cpus=session.cpus,
                minutes=session.minutes,
                expected_start=session.expected_start_at if session.state == "queued" else None,
                started_at=session.started_at,
                ends_at=session.started_at + timedelta(minutes=session.minutes)
                if session.started_at
                else None,
                slurm_job_id=session.slurm_job_id,
            )
            for session, image, client in await self.services.open()
        ]
        return AdminQueue(
            sessions=entries,
            services=services,
            reservations=[Hold(start=r.start, end=r.end, cpus=r.cpus) for r in reservations if r.end > now],
        )

    async def pause(self, admin: Person, paused: bool) -> None:
        """New sessions refused (503 server_paused) and the session nodes drained, or both undone.
        Running sessions go on; queued jobs wait."""
        actor = await self.actor(admin)
        state, reason = ("DRAIN", "paused by the admin") if paused else ("RESUME", "")
        for partition in SESSION_PARTITIONS:
            await self._slurm(self.slurm.set_nodes_state(partition, state, reason))
        await self.settings.set("server.paused", paused, actor.id)
        await self.sessions.audit.record(actor, "server.paused" if paused else "server.resumed")
        await self.sessions.sessions.db.commit()

    async def _session(self, session_id: uuid.UUID):
        found = await self.sessions.sessions.get(session_id)
        if found is None:
            raise NotFound()
        return found

    async def end_session(self, admin: Person, session_id: uuid.UUID) -> None:
        session, project, owner = await self._session(session_id)
        await self.sessions.end(admin, session, project, owner, actor=await self.actor(admin))
        await self.sessions.sessions.db.commit()

    async def extend_session(self, admin: Person, session_id: uuid.UUID, hours: float) -> None:
        session, project, owner = await self._session(session_id)
        await self.sessions.extend(admin, session, project, owner, hours, actor=await self.actor(admin))

    async def set_class(self, admin: Person, job_id: int, job_class: str) -> None:
        await self._slurm(self.slurm.set_qos(job_id, job_class))
        await self.sessions.audit.record(
            await self.actor(admin),
            "job.class_changed",
            target_kind="job",
            target_ref=str(job_id),
            details={"class": job_class},
        )
        await self.sessions.sessions.db.commit()

    # --- settings and classes (roadmap 6.2) ------------------------------------------------------

    async def node(self) -> NodeView | None:
        """The session node's size, next to the cores limit; None while the queue does not answer."""
        try:
            size = await session_node(self.slurm)
        except PlatformUnavailable:
            return None
        return NodeView(cpus=size.cpus, memory_mb=size.memory_mb, memory_mb_per_cpu=size.memory_mb_per_cpu)

    async def editable_settings(self) -> dict:
        stored = await self.settings.all()
        return {key: stored.get(key) for key in sorted(EDITABLE)}

    async def change_settings(self, admin: Person, changes: dict) -> dict:
        """Checked whole against the stored values (domain/settings.py); audited by key, with the
        new values, which are limits and never about files."""
        current = await self.settings.all()
        try:
            result = merged(current, changes)
        except InvalidSetting as error:
            raise InvalidRequest("Configuração inválida.", fields=error.fields) from None
        if "session.cpus" in changes:
            node = await session_node(self.slurm)
            if result["session.cpus"]["max"] > node.cpus:
                raise InvalidRequest(
                    "Configuração inválida.",
                    fields={"session.cpus": f"max above the node's {node.cpus} cores"},
                )
        actor = await self.actor(admin)
        changed = {key: result[key] for key in changes if result[key] != current.get(key)}
        for key, value in changed.items():
            await self.settings.set(key, value, actor.id)
        if changed:
            await self.sessions.audit.record(actor, "settings.changed", details=_flat(changed))
        await self.sessions.sessions.db.commit()
        return await self.editable_settings()

    async def classes(self) -> list[ClassLimit]:
        found = await self._slurm(self.slurm.classes())
        return [
            ClassLimit(job_class=c.name, priority=c.priority, max_cpus=c.max_cpus)
            for c in sorted(found, key=lambda c: -c.priority)
            if c.name in JOB_CLASSES
        ]

    async def change_classes(self, admin: Person, limits: dict[str, int | None]) -> list[ClassLimit]:
        actor = await self.actor(admin)
        for name, cpus in limits.items():
            await self._slurm(self.slurm.set_class_cpus(name, cpus))
        await self.sessions.audit.record(actor, "classes.changed", details=limits)
        await self.sessions.sessions.db.commit()
        return await self.classes()


def _flat(values: dict, prefix: str = "") -> dict:
    """Audit details are flat: {"session.cpus": {"max": 8}} becomes {"session.cpus.max": 8}."""
    result = {}
    for key, value in values.items():
        if isinstance(value, dict):
            result |= _flat(value, f"{prefix}{key}.")
        else:
            result[f"{prefix}{key}"] = value
    return result
