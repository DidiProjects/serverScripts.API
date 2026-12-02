"""The project lock is the database's (roadmap 3.1, decision 12.12): one live session per project
at any instant, whatever the code above does."""

import asyncio
import json
from datetime import UTC, datetime

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tests.conftest import add_project

INSERT = text(
    "INSERT INTO sessions "
    "(project_id, person_id, ide, cpus, memory_mb, hours, mode, state, period, packages) "
    "SELECT p.id, pe.id, 'jupyter', 2, 4914, 2, 'asap', :state, tstzrange(:start, :end), "
    "CAST(:packages AS jsonb) FROM projects p, people pe WHERE p.slug = :slug AND pe.username = :who"
)


def at(hour: int) -> datetime:
    return datetime(2026, 12, 1, hour, tzinfo=UTC)


async def setup(db_sessions):
    await add_project(db_sessions, "painel")
    await add_project(db_sessions, "outro")
    async with db_sessions() as db:
        await db.execute(
            text(
                "INSERT INTO people (username, uid, gid) VALUES ('ana', 10001, 10001), ('bia', 10002, 10002)"
            )
        )
        await db.commit()


async def insert(db_sessions, slug="painel", who="ana", start=10, end=14, state="queued"):
    async with db_sessions() as db:
        await db.execute(
            INSERT,
            {
                "slug": slug,
                "who": who,
                "start": at(start),
                "end": at(end),
                "state": state,
                "packages": json.dumps([]),
            },
        )
        await db.commit()


async def test_overlap_in_one_project_is_refused(db_sessions):
    await setup(db_sessions)
    await insert(db_sessions)
    with pytest.raises(IntegrityError, match="sessions_project_lock"):
        await insert(db_sessions, who="bia", start=13, end=15)


async def test_back_to_back_other_projects_and_finished_sessions_are_fine(db_sessions):
    await setup(db_sessions)
    await insert(db_sessions)
    await insert(db_sessions, start=14, end=16)  # [) ranges only touch
    await insert(db_sessions, slug="outro")
    async with db_sessions() as db:
        await db.execute(
            text(
                "UPDATE sessions SET state = 'cancelled' WHERE lower(period) = :start "
                "AND project_id = (SELECT id FROM projects WHERE slug = 'painel')"
            ),
            {"start": at(10)},
        )
        await db.commit()
    await insert(db_sessions, who="bia")


async def test_simultaneous_requests_one_wins(db_sessions):
    await setup(db_sessions)
    results = await asyncio.gather(
        insert(db_sessions), insert(db_sessions, who="bia"), return_exceptions=True
    )
    assert sorted(type(r).__name__ for r in results) == ["IntegrityError", "NoneType"]


async def test_an_ended_session_must_say_why_and_when(db_sessions):
    await setup(db_sessions)
    with pytest.raises(IntegrityError):
        await insert(db_sessions, state="ended")
