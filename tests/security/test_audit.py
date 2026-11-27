"""The audit never holds a file name (CLAUDE.md; roadmap 1.3)."""

import json

import pytest
from sqlalchemy import text

from app.services.audit import Actor, AuditRejected, AuditService, path_hash

SLUG = "painel-vendas"
FILE = "dados/salarios-2026.xlsx"


async def test_a_file_event_is_stored_by_hash_and_size(db_sessions):
    async with db_sessions() as db:
        await AuditService(db).record(
            Actor("person"),
            "file.uploaded",
            target_kind="file",
            target_ref=path_hash(SLUG, FILE),
            size_bytes=1024,
            details={"via": "tus", "parts": 3},
        )
        await db.commit()
        row = (await db.execute(text("SELECT * FROM audit_events ORDER BY id DESC LIMIT 1"))).mappings().one()
    assert row["target_ref"] == path_hash(SLUG, FILE)
    assert "salarios" not in json.dumps(dict(row), default=str)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"target_kind": "file", "target_ref": FILE},
        {"target_kind": "file"},
        {"target_kind": "session", "target_ref": "dados/x.csv"},
        {"details": {"file_name": "x"}},
        {"details": {"path": "a"}},
        {"details": {"moved_to": "dados/brutos"}},
        {"details": {"original": "salarios.xlsx"}},
        {"details": {"items": ["ok", "relatorio.pdf"]}},
        {"details": {"nested": {"a": 1}}},
        {"details": {"note": "x" * 200}},
    ],
)
async def test_anything_that_could_carry_a_name_is_refused(db_sessions, kwargs):
    async with db_sessions() as db:
        with pytest.raises(AuditRejected):
            await AuditService(db).record(Actor("person"), "file.moved", **kwargs)


async def test_action_must_be_a_dotted_code(db_sessions):
    async with db_sessions() as db:
        with pytest.raises(AuditRejected):
            await AuditService(db).record(Actor("platform"), "Uploaded salarios.xlsx")


def test_path_hash_is_per_project():
    assert path_hash("a", FILE) != path_hash("b", FILE)
    assert len(path_hash(SLUG, FILE)) == 64
