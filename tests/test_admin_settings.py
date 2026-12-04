"""/v1/admin settings and classes (roadmap 6.2)."""

import json
from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from tests.conftest import ADMIN_GROUP, bearer

ADMIN = {"username": "root", "groups": [ADMIN_GROUP], "mfa": True}
ANA = ("ana", [])


def admin():
    return bearer(**ADMIN)


async def test_settings_are_read_changed_and_audited(client, fakes, project, db_sessions):
    before = (await client.get("/v1/admin/settings", headers=admin())).json()["settings"]
    assert before["session.cpus"] == {"min": 1, "max": 8, "default": 2}
    assert before["llm.window"] is None and "server.paused" not in before
    try:
        changed = await client.put("/v1/admin/settings", json={"idle.end_minutes": 45}, headers=admin())
        assert changed.status_code == 200, changed.text
        assert changed.json()["settings"]["idle.end_minutes"] == 45
        for change, key in (({"idle.warn_minutes": 60}, "idle.warn_minutes"), ({"nope": 1}, "nope")):
            wrong = await client.put("/v1/admin/settings", json=change, headers=admin())
            body = wrong.json()
            assert (wrong.status_code, body["code"], list(body["fields"])) == (422, "invalid_request", [key])
            # The refused value is not echoed. request_id is random hex and may hold "60" by chance
            # (CI, 2026-12-02: "...6040bdfc0c"), so it is left out of the check.
            body.pop("request_id", None)
            assert "60" not in json.dumps(body)
        async with db_sessions() as db:
            details = await db.scalar(
                text("SELECT details FROM audit_events WHERE action = 'settings.changed'")
            )
        assert details == {"idle.end_minutes": 45}
        assert (await client.put("/v1/admin/settings", json={}, headers=bearer(*ANA))).status_code == 403
    finally:
        async with db_sessions() as db:
            await db.execute(text("UPDATE admin_settings SET value = '30' WHERE key = 'idle.end_minutes'"))
            await db.commit()


async def test_the_cores_limit_shows_the_node_and_cannot_go_above_it(client, fakes, project):
    _, slurm = fakes
    slurm.node_cpus["ide"], slurm.memory_mb_per_cpu = 22, 4697
    seen = (await client.get("/v1/admin/settings", headers=admin())).json()
    assert seen["node"] == {"cpus": 22, "memory_mb": 22 * 4697, "memory_mb_per_cpu": 4697}
    # The limit was 16 on a 14-core node and a session waited forever (2026-12-04).
    above = {"session.cpus": {"min": 1, "max": 23, "default": 2}}
    wrong = await client.put("/v1/admin/settings", json=above, headers=admin())
    assert (wrong.status_code, list(wrong.json()["fields"])) == (422, ["session.cpus"])


async def test_the_ai_window_takes_cores_from_the_free_periods(client, fakes, project, db_sessions):
    _, slurm = fakes
    slurm.node_cpus["ide"] = 10
    start = (datetime.now(UTC) + timedelta(days=1)).replace(hour=1, minute=0, second=0, microsecond=0)
    query = {"project": "painel", "cpus": 4, "hours": 2, "from": start.isoformat(), "days": 1}
    try:
        free = (await client.get("/v1/sessions/availability", params=query, headers=bearer(*ANA))).json()
        assert datetime.fromisoformat(free["windows"][0]["start"]) == start
        window = {"llm.window": {"start": "00:00", "hours": 6, "cpus": 8}}
        assert (await client.put("/v1/admin/settings", json=window, headers=admin())).status_code == 200
        busy = (await client.get("/v1/sessions/availability", params=query, headers=bearer(*ANA))).json()
        starts = [datetime.fromisoformat(w["start"]) for w in busy["windows"]]
        assert starts and min(starts) >= start.replace(hour=6)
    finally:
        async with db_sessions() as db:
            await db.execute(text("DELETE FROM admin_settings WHERE key = 'llm.window'"))
            await db.commit()


async def test_classes_limits(client, fakes, project, db_sessions):
    _, slurm = fakes
    listed = (await client.get("/v1/admin/classes", headers=admin())).json()
    assert [c["job_class"] for c in listed] == ["alta", "normal", "fundo"]
    reply = await client.put(
        "/v1/admin/classes", json={"limits": {"fundo": 4, "alta": None}}, headers=admin()
    )
    assert reply.status_code == 200, reply.text
    assert {c["job_class"]: c["max_cpus"] for c in reply.json()} == {"alta": None, "normal": None, "fundo": 4}
    assert slurm.class_list["fundo"].max_cpus == 4
    bad = await client.put("/v1/admin/classes", json={"limits": {"vip": 4}}, headers=admin())
    assert bad.status_code == 422
    zero = await client.put("/v1/admin/classes", json={"limits": {"fundo": 0}}, headers=admin())
    assert zero.status_code == 422
