"""Reservations of external services (roadmap 8.1, API.md section 5): cores held for a service's
Slurm account in a period, checked like a booked session (slot boundaries, lead time, free cores
with the scheduling slack, under the same advisory lock) and against the service's own limits:
cores per reservation and hours per week. A reservation takes its period out of everyone's free
periods, since those come from Slurm's reservations."""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from app.core.errors import (
    InvalidRequest,
    LimitExceeded,
    NotFound,
    PlatformUnavailable,
    ReservationConflict,
    ServiceQuotaExceeded,
)
from app.core.logging import get_logger
from app.domain.availability import align_up
from app.infrastructure.database.models import ClientRow, ReservationRow
from app.integrations.slurm.port import Slurm, SlurmError
from app.repositories.clients import ClientRepository
from app.repositories.sessions import SessionRepository
from app.repositories.settings import SettingsRepository
from app.services.audit import Actor, AuditService
from app.services.availability import SESSION_PARTITION, AvailabilityService
from app.services.sessions import SCHEDULE_LOCK

log = get_logger(__name__)
MAX_HOURS = 24


class Reservations:
    def __init__(
        self,
        clients: ClientRepository,
        sessions: SessionRepository,
        settings: SettingsRepository,
        audit: AuditService,
        slurm: Slurm,
        memory_mb_per_cpu: int,
    ) -> None:
        self.clients = clients
        self.db = clients.db
        self.settings = settings
        self.audit = audit
        self.slurm = slurm
        self.free = AvailabilityService(slurm, sessions, settings)
        self.memory_mb_per_cpu = memory_mb_per_cpu

    async def list(self, client: ClientRow) -> list[ReservationRow]:
        return await self.clients.reservations(client.id)

    async def book(
        self, client: ClientRow, start: datetime, end: datetime, cpus: int, now: datetime | None = None
    ) -> ReservationRow:
        now = now or datetime.now(UTC)
        limits = await self.settings.all()
        slot = timedelta(minutes=limits["schedule.slot_minutes"])
        lead = limits["schedule.lead_minutes"]
        if start.tzinfo is None or end.tzinfo is None:
            raise InvalidRequest("Informe início e fim com fuso horário.")
        start, end = start.astimezone(UTC), end.astimezone(UTC)
        if (
            align_up(start, slot) != start
            or align_up(end, slot) != end
            or end <= start
            or start < now + timedelta(minutes=lead["min"])
            or start > now + timedelta(minutes=lead["max"])
        ):
            raise InvalidRequest(
                "Início e fim em blocos de 30 min, com a antecedência permitida.",
                slot_minutes=limits["schedule.slot_minutes"],
                lead_minutes=[lead["min"], lead["max"]],
            )
        hours = (end - start).total_seconds() / 3600
        most = client.max_reservation_cpus or limits["session.cpus"]["max"]
        if not 1 <= cpus <= most or hours > MAX_HOURS:
            raise LimitExceeded(cpus=[1, most], hours=[0.5, MAX_HOURS])
        client_id, account, weekly = client.id, client.slurm_account, client.weekly_hours
        await self.db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": SCHEDULE_LOCK})
        if weekly is not None:
            week = (start - timedelta(days=start.weekday())).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            booked = await self.clients.booked_hours(client_id, week, week + timedelta(days=7))
            if booked + hours > float(weekly):
                raise ServiceQuotaExceeded(
                    "A cota semanal de reservas do serviço acabou.", weekly_hours=float(weekly), booked=booked
                )
        if not await self.free.can_reserve(cpus, start, end, now):
            raise ReservationConflict("Esse período não tem os núcleos livres. Escolha outro.")
        row = await self.clients.add_reservation(
            client_id=client_id,
            kind="client",
            start=start,
            end=end,
            cpus=cpus,
            memory_mb=cpus * self.memory_mb_per_cpu,
            slurm_reservation="pending",
            state="active",
        )
        reservation_id = row.id
        name = f"svc-{reservation_id.hex[:16]}"
        try:
            await self.slurm.create_reservation(
                name, None, start, int(hours * 60), cpus, SESSION_PARTITION, account=account
            )
        except SlurmError as error:
            await self.db.rollback()
            log.warning("service reservation refused", extra={"error": str(error)})
            raise ReservationConflict("Esse período não tem os núcleos livres. Escolha outro.") from None
        await self.clients.set_reservation(reservation_id, slurm_reservation=name)
        await self.audit.record(
            Actor("client", client_id),
            "reservation.created",
            target_kind="reservation",
            target_ref=str(reservation_id),
            details={"cpus": cpus, "hours": hours, "start": start.isoformat()},
        )
        await self.db.commit()
        return await self.clients.reservation(reservation_id)

    async def cancel(self, client: ClientRow, reservation_id: uuid.UUID) -> None:
        row = await self.clients.reservation(reservation_id)
        if row is None or row.client_id != client.id or row.state != "active":
            raise NotFound()
        client_id, name = client.id, row.slurm_reservation
        try:
            await self.slurm.delete_reservation(name)
        except SlurmError as error:
            log.error("service reservation not deleted", extra={"error_type": type(error).__name__})
            raise PlatformUnavailable("Não foi possível cancelar agora; tente de novo.") from None
        await self.clients.set_reservation(reservation_id, state="cancelled")
        await self.audit.record(
            Actor("client", client_id),
            "reservation.cancelled",
            target_kind="reservation",
            target_ref=str(reservation_id),
        )
        await self.db.commit()
