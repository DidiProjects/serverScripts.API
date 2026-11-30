"""GET /v1/events (roadmap 5.4): each open stream sends, in order, the events_outbox rows its person
may see. A NOTIFY on scripts_events (services/notifications) wakes the streams of this replica
(EventBroker); a heartbeat every 25 s keeps Pangolin and Caddy from closing the connection and also
looks for new rows, so a lost LISTEN connection only delays events. A reconnection with
Last-Event-ID gets what it missed in the last 5 minutes (ARQUITETURA, section 7)."""

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.principal import Person
from app.repositories.events import EventRepository

REPLAY = timedelta(minutes=5)
HEARTBEAT_SECONDS = 25.0

Sessions = Callable[[], AbstractAsyncContextManager[AsyncSession]]


def visible(person: Person, audience: dict[str, Any]) -> bool:
    if audience.get("admin") and person.is_admin:
        return True
    if "project" in audience:
        return person.is_member(str(audience["project"]))
    if "person" in audience:
        return audience["person"] == person.username
    return False


def frame(event_id: int, kind: str, payload: dict[str, Any]) -> str:
    return f"id: {event_id}\nevent: {kind}\ndata: {json.dumps(payload, separators=(',', ':'))}\n\n"


async def stream(
    person: Person,
    last_event_id: int | None,
    sessions: Sessions,
    wakeups: asyncio.Queue,
    heartbeat: float = HEARTBEAT_SECONDS,
) -> AsyncIterator[str]:
    async with sessions() as db:
        last = last_event_id if last_event_id is not None else await EventRepository(db).latest_id()
    while True:
        async with sessions() as db:
            rows = await EventRepository(db).after(last, datetime.now(UTC) - REPLAY)
        for row in rows:
            last = row["id"]
            if visible(person, row["audience"]):
                yield frame(row["id"], row["type"], row["payload"])
        if len(rows) == 500:
            continue
        try:
            await asyncio.wait_for(wakeups.get(), timeout=heartbeat)
        except TimeoutError:
            yield ": heartbeat\n\n"
