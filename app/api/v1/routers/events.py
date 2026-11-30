from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends, Header
from fastapi.responses import StreamingResponse

from app.api.v1.dependencies import CurrentPerson
from app.api.v1.integrations import get_event_broker
from app.infrastructure.database.session import get_session_factory
from app.infrastructure.events import EventBroker
from app.services.events import Sessions, stream

router = APIRouter(prefix="/v1/events", tags=["events"])


@router.get("")
async def events(
    person: CurrentPerson,
    broker: Annotated[EventBroker, Depends(get_event_broker)],
    sessions: Annotated[Sessions, Depends(get_session_factory)],
    last_event_id: Annotated[str | None, Header()] = None,
) -> StreamingResponse:
    last = int(last_event_id) if last_event_id and last_event_id.isdigit() else None
    wakeups = await broker.subscribe()

    async def body() -> AsyncIterator[str]:
        try:
            async for chunk in stream(person, last, sessions, wakeups):
                yield chunk
        finally:
            broker.unsubscribe(wakeups)

    # No buffering on the way (Caddy, Pangolin): each event goes out as it is written.
    return StreamingResponse(
        body(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
