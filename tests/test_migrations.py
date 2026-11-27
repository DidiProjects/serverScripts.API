"""Alembic from scratch to head on a real Postgres (roadmap 0.4): tables, seed, and the app's role
unable to change the audit. Needs TEST_DATABASE_URL; without it these tests skip, and a skipped
test is not a green one (CLAUDE.md)."""

import asyncio
import os

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")


def alembic_config() -> Config:
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", URL or "")
    config.attributes["configure_logger"] = False
    return config


async def scalar(sql: str):
    engine = create_async_engine(URL)
    try:
        async with engine.connect() as connection:
            return (await connection.execute(text(sql))).scalar()
    finally:
        await engine.dispose()


async def _ensure_app_role() -> None:
    # What the platform's database bootstrap does before the first migration.
    engine = create_async_engine(URL)
    async with engine.begin() as connection:
        await connection.execute(
            text("DO $$ BEGIN CREATE ROLE scripts_app; EXCEPTION WHEN duplicate_object THEN NULL; END $$")
        )
    await engine.dispose()


@pytest.fixture(scope="module")
def migrated():
    asyncio.run(_ensure_app_role())
    command.downgrade(alembic_config(), "base")
    command.upgrade(alembic_config(), "head")
    yield
    # Back at head: the other tests share this database.
    command.upgrade(alembic_config(), "head")


async def test_tables_exist(migrated):
    for table in ("people", "projects", "project_members", "admin_settings", "audit_events", "events_outbox"):
        assert await scalar(f"SELECT to_regclass('public.{table}') IS NOT NULL"), table


async def test_limits_are_seeded(migrated):
    assert await scalar("SELECT value->>'max' FROM admin_settings WHERE key = 'session.cpus'") == "8"
    assert await scalar("SELECT value FROM admin_settings WHERE key = 'idle.end_minutes'") == 30
    assert await scalar("SELECT count(*) FROM admin_settings WHERE key = 'session.memory_mb_per_cpu'") == 0


async def test_slug_rule_is_the_database_s(migrated):
    engine = create_async_engine(URL)
    try:
        async with engine.connect() as connection:
            with pytest.raises(DBAPIError):
                await connection.execute(
                    text(
                        "INSERT INTO projects (slug, name, kind, gid, expires_at) "
                        "VALUES ('Bad Slug', 'x', 'team', 50001, now())"
                    )
                )
    finally:
        await engine.dispose()


async def test_app_role_cannot_change_the_audit(migrated):
    grants = {
        privilege: await scalar(f"SELECT has_table_privilege('scripts_app', 'audit_events', '{privilege}')")
        for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE")
    }
    assert grants == {"SELECT": True, "INSERT": True, "UPDATE": False, "DELETE": False}
    assert await scalar("SELECT has_table_privilege('scripts_app', 'projects', 'UPDATE')")

    engine = create_async_engine(URL)
    try:
        async with engine.connect() as connection:
            await connection.execute(text("SET ROLE scripts_app"))
            await connection.execute(
                text("INSERT INTO audit_events (actor_kind, action) VALUES ('platform', 'test.inserted')")
            )
            with pytest.raises(DBAPIError, match="permission denied"):
                await connection.execute(text("UPDATE audit_events SET action = 'test.changed'"))
            await connection.rollback()
    finally:
        await engine.dispose()


def test_downgrade_and_upgrade_again(migrated):
    command.downgrade(alembic_config(), "base")
    command.upgrade(alembic_config(), "head")
