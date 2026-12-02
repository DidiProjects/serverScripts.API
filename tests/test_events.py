"""Live events (roadmap 5.4): who sees what, replay after a reconnection, LISTEN/NOTIFY wakeups."""

import asyncio

from sqlalchemy import text

from app.core.principal import Person
from app.infrastructure.events import EventBroker
from app.services.events import stream
from app.services.notifications import Notifier
from tests.conftest import DATABASE_URL
from tests.fakes.mail import FakeMailer

ANA = Person("ana", "Ana", None, frozenset({"exec-proj-painel"}))
ADMIN = Person("root", "Admin", None, frozenset(), mfa=True, is_admin=True)


async def publish(db_sessions, *events) -> list[int]:
    async with db_sessions() as db:
        notifier = Notifier(db, FakeMailer())
        for audience, kind in events:
            await notifier.event(audience, kind, {"kind": kind})
        await db.commit()
        return list((await db.execute(text("SELECT id FROM events_outbox ORDER BY id"))).scalars())


async def take(chunks, n) -> list[str]:
    return [await asyncio.wait_for(anext(chunks), 3) for _ in range(n)]


async def test_a_reconnection_gets_only_what_its_person_may_see(db_sessions):
    ids = await publish(
        db_sessions,
        ({"project": "painel"}, "session.queued"),
        ({"project": "outro"}, "session.queued"),
        ({"person": "ana"}, "session.ending"),
        ({"admin": True}, "admin.alert"),
        ({"person": "bia"}, "session.ending"),
    )
    chunks = stream(ANA, ids[0] - 1, db_sessions, asyncio.Queue(), heartbeat=0.2)

    first, second, beat = await take(chunks, 3)

    assert first == f'id: {ids[0]}\nevent: session.queued\ndata: {{"kind":"session.queued"}}\n\n'
    assert second.startswith(f"id: {ids[2]}\nevent: session.ending\n")
    assert beat == ": heartbeat\n\n"
    admin = stream(ADMIN, ids[0] - 1, db_sessions, asyncio.Queue(), heartbeat=0.2)
    assert (await take(admin, 1))[0].startswith(f"id: {ids[3]}\nevent: admin.alert")


async def test_a_new_stream_starts_now_and_old_events_are_not_replayed(db_sessions):
    [old] = await publish(db_sessions, ({"project": "painel"}, "before"))
    async with db_sessions() as db:
        await db.execute(text("UPDATE events_outbox SET at = now() - interval '10 minutes'"))
        await db.commit()
    wakeups: asyncio.Queue = asyncio.Queue()
    fresh = stream(ANA, None, db_sessions, wakeups, heartbeat=5)
    replay = stream(ANA, 0, db_sessions, asyncio.Queue(), heartbeat=0.2)

    task = asyncio.ensure_future(anext(fresh))
    await asyncio.sleep(0.2)
    ids = await publish(db_sessions, ({"project": "painel"}, "after"))
    wakeups.put_nowait(None)

    assert (await asyncio.wait_for(task, 3)).startswith(f"id: {ids[-1]}\nevent: after")
    assert (await take(replay, 1))[0].startswith(f"id: {ids[-1]}\nevent: after")
    assert old < ids[-1]


async def test_notify_wakes_the_streams_of_this_replica(db_sessions):
    broker = EventBroker(DATABASE_URL)
    wakeups = await broker.subscribe()
    try:
        await publish(db_sessions, ({"project": "painel"}, "session.ready"))
        assert await asyncio.wait_for(wakeups.get(), 3) is None
    finally:
        broker.unsubscribe(wakeups)
        await broker.close()


async def test_events_need_a_person(client):
    assert (await client.get("/v1/events")).status_code == 401
