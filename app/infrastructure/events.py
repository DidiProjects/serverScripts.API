"""LISTEN scripts_events, once per process: every NOTIFY wakes the open event streams, which then
read events_outbox themselves (the notification carries only the id)."""

import asyncio

import asyncpg

from app.core.logging import get_logger

log = get_logger(__name__)
CHANNEL = "scripts_events"


class EventBroker:
    def __init__(self, dsn: str) -> None:
        # SQLAlchemy's URL names the driver; asyncpg takes the plain one.
        self.dsn = dsn.replace("postgresql+asyncpg://", "postgresql://", 1)
        self.queues: set[asyncio.Queue] = set()
        self.connection: asyncpg.Connection | None = None
        self.lock = asyncio.Lock()

    def _wake(self, *_args) -> None:
        for queue in list(self.queues):
            if queue.empty():
                queue.put_nowait(None)

    async def _listen(self) -> None:
        async with self.lock:
            if self.connection is not None and not self.connection.is_closed():
                return
            try:
                self.connection = await asyncpg.connect(self.dsn)
                await self.connection.add_listener(CHANNEL, self._wake)
            except (OSError, asyncpg.PostgresError) as error:
                # The streams still look for events at every heartbeat.
                self.connection = None
                log.warning("events: LISTEN unavailable", extra={"error_type": type(error).__name__})

    async def subscribe(self) -> asyncio.Queue:
        await self._listen()
        queue: asyncio.Queue = asyncio.Queue(maxsize=1)
        self.queues.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self.queues.discard(queue)

    async def close(self) -> None:
        if self.connection is not None:
            await self.connection.close()
            self.connection = None
