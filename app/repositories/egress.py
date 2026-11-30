import uuid
from datetime import date
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class EgressRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def sessions_by_job(self, job_ids: set[int]) -> dict[int, uuid.UUID]:
        if not job_ids:
            return {}
        rows = await self.db.execute(
            text("SELECT slurm_job_id, id FROM sessions WHERE slurm_job_id = ANY(:jobs)"),
            {"jobs": list(job_ids)},
        )
        return {job: session for job, session in rows.tuples().all()}

    async def insert(self, rows: list[dict[str, Any]]) -> None:
        await self.db.execute(
            text(
                "INSERT INTO egress_events (at, session_id, source, destination, method, bytes_out, "
                "bytes_in, files, commits, decision, block_reason) VALUES (:at, :session_id, :source, "
                ":destination, :method, :bytes_out, :bytes_in, :files, :commits, :decision, :block_reason)"
            ),
            rows,
        )

    async def bytes_out(self, session_id: uuid.UUID, day: date) -> int:
        # sum() of BIGINT is NUMERIC in Postgres: back to int for the event's JSON.
        return int(
            await self.db.scalar(
                text(
                    "SELECT coalesce(sum(bytes_out), 0) FROM egress_events WHERE session_id = :s "
                    "AND at >= CAST(:day AS date) AND at < CAST(:day AS date) + 1"
                ),
                {"s": session_id, "day": day},
            )
        )

    async def alert_once(self, session_id: uuid.UUID, day: date, sent: int) -> bool:
        """True only for the first alert of the session on that day."""
        inserted = await self.db.scalar(
            text(
                "INSERT INTO egress_alerts (session_id, day, bytes_out) VALUES (:s, :day, :b) "
                "ON CONFLICT DO NOTHING RETURNING 1"
            ),
            {"s": session_id, "day": day, "b": sent},
        )
        return inserted is not None

    async def listing(
        self, session_id: uuid.UUID | None, decision: str | None, before: int | None, limit: int
    ) -> list[dict[str, Any]]:
        rows = await self.db.execute(
            text(
                "SELECT e.id, e.at, e.session_id, p.slug AS project, pe.username AS person, e.source, "
                "e.destination, e.method, e.bytes_out, e.bytes_in, e.files AS changes, e.commits, "
                "e.decision, e.block_reason FROM egress_events e "
                "LEFT JOIN sessions s ON s.id = e.session_id "
                "LEFT JOIN projects p ON p.id = s.project_id "
                "LEFT JOIN people pe ON pe.id = s.person_id "
                "WHERE (CAST(:session AS uuid) IS NULL OR e.session_id = :session) "
                "AND (CAST(:decision AS text) IS NULL OR e.decision = :decision) "
                "AND (CAST(:before AS bigint) IS NULL OR e.id < :before) "
                "ORDER BY e.id DESC LIMIT :limit"
            ),
            {"session": session_id, "decision": decision, "before": before, "limit": limit},
        )
        return [dict(row) for row in rows.mappings().all()]

    async def audit(
        self, action: str | None, project: str | None, before: int | None, limit: int
    ) -> list[dict[str, Any]]:
        rows = await self.db.execute(
            text(
                "SELECT a.id, a.at, a.actor_kind, pe.username AS actor, a.action, p.slug AS project, "
                "a.target_kind, a.target_ref, a.size_bytes, a.details FROM audit_events a "
                "LEFT JOIN people pe ON pe.id = a.actor_id "
                "LEFT JOIN projects p ON p.id = a.project_id "
                "WHERE (CAST(:action AS text) IS NULL OR a.action = :action) "
                "AND (CAST(:project AS text) IS NULL OR p.slug = :project) "
                "AND (CAST(:before AS bigint) IS NULL OR a.id < :before) "
                "ORDER BY a.id DESC LIMIT :limit"
            ),
            {"action": action, "project": project, "before": before, "limit": limit},
        )
        return [dict(row) for row in rows.mappings().all()]

    async def session_owner(self, session_id: uuid.UUID) -> tuple[str, str] | None:
        row = await self.db.execute(
            text(
                "SELECT p.slug, pe.username FROM sessions s JOIN projects p ON p.id = s.project_id "
                "JOIN people pe ON pe.id = s.person_id WHERE s.id = :s"
            ),
            {"s": session_id},
        )
        found = row.tuples().first()
        return (found[0], found[1]) if found else None
