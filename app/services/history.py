"""The admin's history (INFRA docs/plano/UX-SERVIDOR.md, 3.4): one list of what people and services
ran, newest first, filtered by who asked."""

from datetime import datetime, timedelta
from typing import Literal

from app.domain.schemas.admin import HistoryEntry
from app.repositories.history import LIMIT, HistoryRepository
from app.repositories.service_sessions import ServiceSessionRepository

Kind = Literal["all", "person", "service"]


def _span(start: datetime | None, end: datetime | None) -> timedelta | None:
    return end - start if start and end else None


class HistoryService:
    def __init__(self, history: HistoryRepository, services: ServiceSessionRepository) -> None:
        self.history = history
        self.services = services

    async def entries(self, kind: Kind, since: datetime | None, until: datetime | None) -> list[HistoryEntry]:
        found: list[HistoryEntry] = []
        if kind in ("all", "person"):
            for session, project, person in await self.history.sessions(since, until):
                found.append(
                    HistoryEntry(
                        id=session.id,
                        at=session.started_at or session.created_at,
                        kind="person",
                        who=person.username,
                        what="session",
                        ide=session.ide,
                        project=project.name,
                        cpus=session.cpus,
                        memory_mb=session.memory_mb,
                        duration=_span(session.started_at, session.ended_at),
                        state=session.state,
                        end_reason=session.end_reason,
                    )
                )
        if kind in ("all", "service"):
            for session, image, client in await self.services.ended(since, until):
                found.append(
                    HistoryEntry(
                        id=session.id,
                        at=session.started_at or session.created_at,
                        kind="service",
                        who=client,
                        what="service_session",
                        service=image.name,
                        gpus=session.gpus,
                        cpus=session.cpus,
                        duration=_span(session.started_at, session.ended_at),
                        state=session.state,
                        end_reason=session.end_reason,
                    )
                )
            for batch, service in await self.history.batches(since, until):
                found.append(
                    HistoryEntry(
                        id=batch.id,
                        at=batch.run_started_at or batch.created_at,
                        kind="service",
                        who=service,
                        what="llm_batch",
                        duration=_span(batch.run_started_at, batch.finished_at),
                        state=batch.state,
                        items_total=batch.items_total,
                        items_done=batch.items_done,
                    )
                )
            for reservation, service in await self.history.reservations(since, until):
                period = reservation.period
                found.append(
                    HistoryEntry(
                        id=reservation.id,
                        at=period.lower,
                        kind="service",
                        who=service,
                        what="reservation",
                        cpus=reservation.cpus,
                        memory_mb=reservation.memory_mb,
                        duration=_span(period.lower, period.upper),
                        state=reservation.state,
                    )
                )
        found.sort(key=lambda entry: entry.at, reverse=True)
        return found[:LIMIT]
