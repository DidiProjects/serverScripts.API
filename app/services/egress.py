"""What leaves the sessions (roadmap 6.5): the records of egress-log (pkg-proxy, egress-proxy) and
git-gateway arrive in batches and are stored whole or not at all, since a batch without a 2xx comes
back entire. A session that sends more than egress.alert_bytes_per_day in a day (UTC) raises one
alert for the admin that day: the live event admin.egress_alert and an audit entry. Destinations
are domains or public origins, never paths."""

from collections import defaultdict
from datetime import UTC, date, datetime

from app.core.logging import get_logger
from app.repositories.egress import EgressRepository
from app.repositories.settings import SettingsRepository
from app.services.audit import Actor, AuditService
from app.services.notifications import Notifier

log = get_logger(__name__)


class EgressService:
    def __init__(
        self, egress: EgressRepository, settings: SettingsRepository, audit: AuditService, notifier: Notifier
    ) -> None:
        self.egress = egress
        self.settings = settings
        self.audit = audit
        self.notifier = notifier

    async def ingest(self, events: list[dict]) -> int:
        sessions = await self.egress.sessions_by_job({e["job_id"] for e in events if e["job_id"]})
        rows = []
        for event in events:
            rows.append(
                {
                    "at": event["at"],
                    "session_id": sessions.get(event["job_id"]) if event["job_id"] else None,
                    "source": event["source"],
                    "destination": event["destination"],
                    "method": event.get("method"),
                    "bytes_out": event.get("bytes_out") or 0,
                    "bytes_in": event.get("bytes_in") or 0,
                    "files": event.get("files"),
                    "commits": event.get("commits"),
                    "decision": event["decision"],
                    "block_reason": event.get("block_reason"),
                }
            )
        if rows:
            await self.egress.insert(rows)
        await self._alerts(rows)
        await self.egress.db.commit()
        return len(rows)

    async def events(self, session_id, decision: str | None, before: int | None, limit: int) -> list[dict]:
        return await self.egress.listing(session_id, decision, before, limit)

    async def audit_log(
        self, action: str | None, project: str | None, before: int | None, limit: int
    ) -> list[dict]:
        return await self.egress.audit(action, project, before, limit)

    async def _alerts(self, rows: list[dict]) -> None:
        limit = (await self.settings.all())["egress.alert_bytes_per_day"]
        days: dict = defaultdict(set)
        for row in rows:
            if row["session_id"] and row["bytes_out"]:
                days[row["session_id"]].add(_day(row["at"]))
        for session_id, session_days in days.items():
            for day in sorted(session_days):
                sent = await self.egress.bytes_out(session_id, day)
                if sent <= limit or not await self.egress.alert_once(session_id, day, sent):
                    continue
                owner = await self.egress.session_owner(session_id)
                project, person = owner or (None, None)
                payload = {
                    "session_id": str(session_id),
                    "project": project,
                    "person": person,
                    "bytes_out": sent,
                    "day": day.isoformat(),
                }
                await self.notifier.event({"admin": True}, "admin.egress_alert", payload)
                await self.audit.record(
                    Actor("platform"),
                    "egress.alert",
                    target_kind="session",
                    target_ref=str(session_id),
                    size_bytes=sent,
                    details={"day": day.isoformat(), "limit": limit},
                )
                log.warning("egress alert", extra={"session": str(session_id), "bytes_out": sent})


def _day(moment: datetime) -> date:
    return moment.astimezone(UTC).date()
