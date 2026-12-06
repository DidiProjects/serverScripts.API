"""AI batches (roadmap 8.2): a service's items go to a job in partition llm, class fundo, as the AI
user; preemption requeues it and the AI time adds up across runs; answers are read back."""

import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from app.integrations.llm_files import BatchFilesOnDisk, parse_results
from app.services.audit import AuditService
from app.services.llm_batches import LlmBatches
from tests.test_reservations import register, service

ITEMS = [{"id": "vaga-1", "prompt": "Resuma a vaga 1"}, {"id": "vaga-2", "prompt": "Resuma a vaga 2"}]


pytestmark = pytest.mark.usefixtures("services")


async def follow(db_sessions, slurm, files, at):
    async with db_sessions() as db:
        return await LlmBatches(db, slurm, files, AuditService(db), "scripts-llm", 8).follow(at)


def answer(files, batch_id, item_id, response="ok"):
    files.lines.setdefault(uuid.UUID(batch_id), []).append(json.dumps({"id": item_id, "response": response}))


async def test_a_batch_runs_is_preempted_resumes_and_ends(client, fakes, project, files, db_sessions):
    _, slurm = fakes
    await register(client)
    created = await client.post(
        "/v1/llm/batches", json={"items": ITEMS, "max_ai_minutes": 30}, headers=service()
    )
    assert created.status_code == 201, created.text
    batch = created.json()
    assert (batch["state"], batch["items_total"]) == ("queued", 2)
    [(job_id, (spec, user, _))] = slurm.jobs.items()
    assert (spec.partition, spec.qos, spec.account, spec.cpus, user) == (
        "llm",
        "fundo",
        "svc-linkedinho",
        8,
        "scripts-llm",
    )
    assert spec.environment == {"LLM_BATCH": batch["id"]} and spec.time_limit_minutes == 30
    assert files.items[uuid.UUID(batch["id"])] == ITEMS

    t0 = datetime.now(UTC)
    slurm.set_state(job_id, "RUNNING", start_time=t0)
    answer(files, batch["id"], "vaga-1")
    await follow(db_sessions, slurm, files, t0 + timedelta(minutes=5))
    running = (await client.get(f"/v1/llm/batches/{batch['id']}", headers=service())).json()
    assert (running["state"], running["items_done"]) == ("running", 1)

    slurm.set_state(job_id, "PENDING")  # a session preempted it; Slurm requeued it
    await follow(db_sessions, slurm, files, t0 + timedelta(minutes=10))
    preempted = (await client.get(f"/v1/llm/batches/{batch['id']}", headers=service())).json()
    assert (preempted["state"], preempted["preemptions"], preempted["ai_seconds_used"]) == (
        "preempted",
        1,
        600,
    )

    t1 = t0 + timedelta(minutes=20)
    slurm.set_state(job_id, "RUNNING", start_time=t1)
    await follow(db_sessions, slurm, files, t1 + timedelta(minutes=1))
    answer(files, batch["id"], "vaga-2", "resumo 2")
    slurm.set_state(job_id, "COMPLETED")
    await follow(db_sessions, slurm, files, t1 + timedelta(minutes=3))
    done = (await client.get(f"/v1/llm/batches/{batch['id']}", headers=service())).json()
    assert (done["state"], done["items_done"], done["ai_seconds_used"]) == ("done", 2, 600 + 180)
    results = (await client.get(f"/v1/llm/batches/{batch['id']}/results", headers=service())).json()
    assert results == {
        "items": [{"id": "vaga-1", "response": "ok"}, {"id": "vaga-2", "response": "resumo 2"}]
    }


async def test_the_ai_time_counts_every_run(client, fakes, project, files, db_sessions):
    _, slurm = fakes
    await register(client)
    batch = (
        await client.post("/v1/llm/batches", json={"items": ITEMS, "max_ai_minutes": 10}, headers=service())
    ).json()
    [job_id] = slurm.jobs
    t0 = datetime.now(UTC)
    slurm.set_state(job_id, "RUNNING", start_time=t0)
    await follow(db_sessions, slurm, files, t0 + timedelta(minutes=1))
    slurm.set_state(job_id, "PENDING")
    await follow(db_sessions, slurm, files, t0 + timedelta(minutes=8))
    slurm.set_state(job_id, "RUNNING", start_time=t0 + timedelta(minutes=9))
    await follow(db_sessions, slurm, files, t0 + timedelta(minutes=12))
    ended = (await client.get(f"/v1/llm/batches/{batch['id']}", headers=service())).json()
    assert (ended["state"], ended["ai_seconds_used"]) == ("timed_out", 600)
    assert slurm.jobs[job_id][2].state == "CANCELLED"


async def test_refusals(client, fakes, project, files, db_sessions):
    await register(client)
    duplicate = await client.post(
        "/v1/llm/batches", json={"items": [ITEMS[0], ITEMS[0]], "max_ai_minutes": 5}, headers=service()
    )
    assert (duplicate.status_code, duplicate.json()["code"]) == (422, "invalid_request")
    too_long = await client.post(
        "/v1/llm/batches", json={"items": ITEMS, "max_ai_minutes": 61}, headers=service()
    )
    assert (too_long.status_code, too_long.json()["code"]) == (422, "limit_exceeded")
    batch = (await client.post("/v1/llm/batches", json={"items": ITEMS}, headers=service())).json()
    await register(
        client,
        authentik_client_id="outro",
        authentik_application="outro",
        name="outro",
        slurm_account="svc-outro",
    )
    assert (await client.get(f"/v1/llm/batches/{batch['id']}", headers=service("outro"))).status_code == 404
    async with db_sessions() as db:
        assert await db.scalar(text("SELECT count(*) FROM llm_batches")) == 1


def test_the_batch_folder(tmp_path):
    files = BatchFilesOnDisk(str(tmp_path))
    batch_id = uuid.uuid4()
    files.write_items(batch_id, ITEMS)
    lines = (tmp_path / str(batch_id) / "items.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["id"] for line in lines] == ["vaga-1", "vaga-2"]
    (tmp_path / str(batch_id) / "results.jsonl").write_text(
        '{"id": "vaga-1", "response": "a"}\n{"id": "vaga-2", "resp', encoding="utf-8"
    )
    assert files.results(batch_id) == {"vaga-1": "a"}
    assert parse_results(
        [
            '{"id": 1, "response": "x"}',
            "[]",
            '{"id": "a", "response": "first"}',
            '{"id": "a", "response": "again"}',
        ]
    ) == {"a": "first"}


async def test_the_admin_sees_and_cancels_batches(client, fakes, project, files, db_sessions):
    from tests.conftest import ADMIN_GROUP, bearer

    admin = bearer("root", [ADMIN_GROUP], mfa=True)
    _, slurm = fakes
    await register(client)
    batch = (await client.post("/v1/llm/batches", json={"items": ITEMS}, headers=service())).json()
    [listed] = (await client.get("/v1/admin/llm/batches", headers=admin)).json()
    assert (listed["id"], listed["service"], listed["state"], listed["items_total"]) == (
        batch["id"],
        "linkedinho",
        "queued",
        2,
    )
    assert "items" not in listed
    assert (
        await client.post(f"/v1/admin/llm/batches/{batch['id']}/cancel", headers=admin)
    ).status_code == 204
    [job_id] = slurm.jobs
    assert slurm.jobs[job_id][2].state == "CANCELLED"
    assert (await client.get(f"/v1/llm/batches/{batch['id']}", headers=service())).json()[
        "state"
    ] == "cancelled"
    async with db_sessions() as db:
        assert (
            await db.scalar(text("SELECT actor_kind FROM audit_events WHERE action = 'llm.batch_cancelled'"))
            == "admin"
        )
    assert (await client.get("/v1/admin/llm/batches", headers=bearer("ana", []))).status_code == 403
