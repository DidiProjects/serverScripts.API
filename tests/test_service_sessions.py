"""Service sessions (INFRA plan 5.10, roadmap 9): a registered service opens a session from an option
the admin registered for it (the first whose GPUs are free, else the one on cores), follows it
until it answers, talks to it only through the API's relay, and loses it when idle, at the end of
its period or when it says it is done."""

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import text

from app.api.v1.integrations import get_service_relay
from app.infrastructure.database.session import get_session_factory
from app.integrations.service_relay import HttpServiceRelay
from app.services.audit import AuditService
from app.services.service_sessions import ServiceSessions
from tests.conftest import bearer
from tests.fakes.service_relay import FakeServiceRelay
from tests.test_reservations import ADMIN, ANA, register, service

DIGEST = "ab" * 32
IMAGE = {
    "name": "trem-ia",
    "image_ref": f"ghcr.io/didiprojects/trem-ia@sha256:{DIGEST}",
    "model": "modelo.gguf",
    "health_route": "/health",
    "cpus": 18,
    "max_minutes": 120,
    "idle_minutes": 15,
}
HOOK = "https://trem.example/hooks"

pytestmark = pytest.mark.usefixtures("services")


@pytest.fixture
def relay(app, db_sessions) -> FakeServiceRelay:
    fake = FakeServiceRelay()
    app.dependency_overrides[get_service_relay] = lambda: fake
    app.dependency_overrides[get_session_factory] = lambda: db_sessions
    return fake


async def registered(client, **image) -> str:
    """The service and one image of it, as the admin registers them; the client's id."""
    found = await register(client, callback_url=HOOK)
    reply = await client.post(
        f"/v1/admin/clients/{found['id']}/service-images", json={**IMAGE, **image}, headers=bearer(**ADMIN)
    )
    assert reply.status_code == 201, reply.text
    return found["id"]


async def follow(db_sessions, slurm, relay, at):
    async with db_sessions() as db:
        return await ServiceSessions(db, slurm, relay, AuditService(db), "scripts-svc").follow(at)


async def open_session(client, **body):
    reply = await client.post(
        "/v1/services", json={"service": "trem-ia", "minutes": 60, **body}, headers=service()
    )
    return reply


async def hooks(db_sessions) -> list[dict]:
    async with db_sessions() as db:
        rows = await db.execute(
            text("SELECT payload FROM webhook_deliveries WHERE event = 'service.state_changed' ORDER BY id")
        )
        return [row[0] for row in rows]


async def test_a_session_opens_as_a_normal_job_for_its_period(client, fakes, relay, db_sessions):
    _, slurm = fakes
    await registered(client)
    reply = await open_session(client)
    assert reply.status_code == 201, reply.text
    opened = reply.json()
    assert (opened["state"], opened["service"], opened["digest"]) == ("queued", "trem-ia", DIGEST)
    assert (opened["models"], opened["gpus"], opened["cpus"]) == (["modelo.gguf"], 0, 18)
    assert "port" not in opened
    [(_, (spec, user, _))] = slurm.jobs.items()
    assert (spec.partition, spec.qos, spec.account, spec.cpus, spec.time_limit_minutes, user) == (
        "svc",
        "normal",
        "svc-linkedinho",
        18,
        60,
        "scripts-svc",
    )
    assert spec.environment == {
        "SERVICE_ID": opened["id"],
        "SERVICE_IMAGE": DIGEST,
        "SERVICE_PORT": "21000",
        "SERVICE_GPUS": "0",
        "SERVICE_MODELS": "modelo.gguf",
    }
    assert (spec.gpus, spec.standard_output) == (0, "/dev/null")
    assert (await open_session(client)).status_code == 201
    ports = sorted(spec.environment["SERVICE_PORT"] for spec, _, _ in slurm.jobs.values())
    assert ports == ["21000", "21001"]


async def test_only_what_the_admin_registered_opens(client, fakes, relay):
    await registered(client)
    assert (await open_session(client, service="outra")).status_code == 404
    too_long = await open_session(client, minutes=121)
    assert too_long.status_code == 422 and too_long.json()["code"] == "limit_exceeded"


async def test_the_admin_registers_only_pinned_images_of_the_platform(client, fakes, relay):
    found = await register(client)
    url = f"/v1/admin/clients/{found['id']}/service-images"
    for bad in (
        {"image_ref": "ghcr.io/didiprojects/trem-ia:latest"},
        {"image_ref": f"docker.io/library/trem-ia@sha256:{DIGEST}"},
        {"model": "../segredos/chave"},
        {"health_route": "http://outro/health"},
    ):
        assert (await client.post(url, json={**IMAGE, **bad}, headers=bearer(**ADMIN))).status_code == 422, (
            bad
        )
    assert (await client.post(url, json=IMAGE, headers=bearer(*ANA))).status_code == 403
    images = (await client.get(url, headers=bearer(**ADMIN))).json()
    assert images == []


async def test_a_retired_image_no_longer_opens(client, fakes, relay):
    client_id = await registered(client)
    [image] = (
        await client.get(f"/v1/admin/clients/{client_id}/service-images", headers=bearer(**ADMIN))
    ).json()
    assert (
        await client.delete(f"/v1/admin/service-images/{image['id']}", headers=bearer(**ADMIN))
    ).status_code == 204
    assert (await open_session(client)).status_code == 404


GPU = {
    **IMAGE,
    "image_ref": f"ghcr.io/didiprojects/trem-ia-gpu@sha256:{'cd' * 32}",
    "model": "grande.gguf",
    "gpus": 1,
    "cpus": 4,
}


async def add_option(client, client_id, option):
    url = f"/v1/admin/clients/{client_id}/service-images"
    reply = await client.post(url, json=option, headers=bearer(**ADMIN))
    assert reply.status_code == 201, reply.text
    return reply.json()


async def options(client, client_id) -> list[dict]:
    url = f"/v1/admin/clients/{client_id}/service-images"
    return (await client.get(url, headers=bearer(**ADMIN))).json()


async def order(client, client_id, ids, name="trem-ia"):
    url = f"/v1/admin/clients/{client_id}/services/{name}/order"
    return await client.put(url, json={"ids": ids}, headers=bearer(**ADMIN))


async def test_the_gpu_option_when_its_gpu_is_free_else_the_one_on_cores(client, fakes, relay):
    _, slurm = fakes
    client_id = await registered(client)
    [on_cores_option] = await options(client, client_id)
    gpu_option = await add_option(client, client_id, GPU)
    assert (await order(client, client_id, [gpu_option["id"], on_cores_option["id"]])).status_code == 204

    # No GPU on the node today: the session goes on cores, with the model for cores.
    on_cores = (await open_session(client)).json()
    assert (on_cores["gpus"], on_cores["cpus"], on_cores["digest"], on_cores["models"]) == (
        0,
        18,
        DIGEST,
        ["modelo.gguf"],
    )

    slurm.gpus["svc"] = 1
    on_gpu = (await open_session(client)).json()
    assert (on_gpu["gpus"], on_gpu["cpus"], on_gpu["models"]) == (1, 4, ["grande.gguf"])
    spec = slurm.jobs[max(slurm.jobs)][0]
    assert (spec.gpus, spec.cpus, spec.environment["SERVICE_GPUS"]) == (1, 4, "1")

    # Slurm still counts that GPU free while its job waits: the next one goes on cores.
    assert (await open_session(client)).json()["gpus"] == 0

    # Slurm not answering about its nodes is no GPU, not a failure.
    slurm.refuse_nodes = True
    assert (await open_session(client)).json()["gpus"] == 0


async def test_a_service_only_on_gpus_without_a_free_one_is_unavailable(client, fakes, relay):
    found = await register(client, callback_url=HOOK)
    await add_option(client, found["id"], GPU)
    reply = await open_session(client)
    assert (reply.status_code, reply.json()["code"]) == (503, "platform_unavailable")


async def test_a_new_option_goes_last_and_the_admin_orders_them(client, fakes, relay):
    client_id = await registered(client)
    newer = "ef" * 32
    added = await add_option(
        client, client_id, {**IMAGE, "image_ref": f"ghcr.io/didiprojects/trem-ia@sha256:{newer}"}
    )
    first, second = await options(client, client_id)
    assert (first["digest"], second["digest"], second["preference"]) == (DIGEST, newer, 2)
    assert (await open_session(client)).json()["digest"] == DIGEST

    assert (await order(client, client_id, [added["id"], first["id"]])).status_code == 204
    assert [option["digest"] for option in await options(client, client_id)] == [newer, DIGEST]
    assert (await open_session(client)).json()["digest"] == newer

    # The order names every active option once, of that service.
    assert (await order(client, client_id, [added["id"]])).status_code == 422
    assert (await order(client, client_id, [added["id"], added["id"]])).status_code == 422
    assert (await order(client, client_id, [added["id"]], name="outra")).status_code == 404


async def test_a_retired_option_leaves_the_list_and_the_order(client, fakes, relay):
    client_id = await registered(client)
    added = await add_option(client, client_id, {**IMAGE, "cpus": 4})
    first, _ = await options(client, client_id)
    await client.delete(f"/v1/admin/service-images/{first['id']}", headers=bearer(**ADMIN))
    assert [option["id"] for option in await options(client, client_id)] == [added["id"]]
    assert (await order(client, client_id, [added["id"]])).status_code == 204
    assert (await open_session(client)).json()["cpus"] == 4


async def test_the_admin_changes_an_option_in_place(client, fakes, relay):
    _, slurm = fakes
    client_id = await registered(client)
    [option] = await options(client, client_id)
    url = f"/v1/admin/service-images/{option['id']}"
    reply = await client.patch(url, json={"cpus": 6, "model": "outro.gguf"}, headers=bearer(**ADMIN))
    assert reply.status_code == 200, reply.text
    assert (reply.json()["cpus"], reply.json()["model"], reply.json()["digest"]) == (6, "outro.gguf", DIGEST)
    opened = (await open_session(client)).json()
    assert (opened["cpus"], opened["models"]) == (6, ["outro.gguf"])
    assert slurm.jobs[max(slurm.jobs)][0].environment["SERVICE_MODELS"] == "outro.gguf"

    cleared = await client.patch(url, json={"model": None}, headers=bearer(**ADMIN))
    assert cleared.json()["model"] is None
    bad = await client.patch(url, json={"model": "../x"}, headers=bearer(**ADMIN))
    assert bad.status_code == 422
    assert (await client.patch(url, json={"cpus": 2}, headers=bearer(*ANA))).status_code == 403


async def test_a_session_waiting_for_cores_tells_when_slurm_expects_it(client, fakes, relay, db_sessions):
    _, slurm = fakes
    await registered(client)
    opened = (await open_session(client)).json()
    assert opened["expected_start"] is None
    [job_id] = slurm.jobs
    expected = datetime(2026, 12, 7, 14, 30, tzinfo=UTC)
    slurm.set_state(job_id, "PENDING", start_time=expected)
    await follow(db_sessions, slurm, relay, datetime.now(UTC))
    waiting = (await client.get(f"/v1/services/{opened['id']}", headers=service())).json()
    assert (waiting["state"], datetime.fromisoformat(waiting["expected_start"])) == ("queued", expected)
    slurm.set_state(job_id, "RUNNING", start_time=expected)
    await follow(db_sessions, slurm, relay, expected)
    assert (await client.get(f"/v1/services/{opened['id']}", headers=service())).json()[
        "expected_start"
    ] is None


async def test_a_session_runs_answers_and_is_relayed_only_when_ready(client, fakes, relay, db_sessions):
    _, slurm = fakes
    await registered(client)
    opened = (await open_session(client)).json()
    [job_id] = slurm.jobs
    url = f"/v1/services/{opened['id']}/http/v1/chat/completions"
    early = await client.post(url, json={"prompt": "oi"}, headers=service())
    assert (early.status_code, early.json()["code"]) == (409, "service_not_ready")

    t0 = datetime.now(UTC)
    await follow(db_sessions, slurm, relay, t0)
    assert (await client.get(f"/v1/services/{opened['id']}", headers=service())).json()["state"] == "queued"
    slurm.set_state(job_id, "RUNNING", start_time=t0)
    await follow(db_sessions, slurm, relay, t0 + timedelta(seconds=15))
    assert (await client.get(f"/v1/services/{opened['id']}", headers=service())).json()["state"] == "starting"
    await follow(db_sessions, slurm, relay, t0 + timedelta(seconds=30))  # still loading the model
    relay.up.add(21000)
    await follow(db_sessions, slurm, relay, t0 + timedelta(seconds=45))
    assert relay.health[-1] == (21000, "/health")
    assert (await client.get(f"/v1/services/{opened['id']}", headers=service())).json()["state"] == "running"
    assert [hook["state"] for hook in await hooks(db_sessions)] == ["starting", "running"]

    reply = await client.post(
        url + "?stream=1",
        content=json.dumps({"prompt": "oi"}),
        headers={**service(), "Content-Type": "application/json"},
    )
    assert reply.status_code == 200
    assert reply.headers["content-type"] == "text/event-stream"
    assert reply.content == b"data: ola\n\ndata: [DONE]\n\n"
    [call] = relay.calls
    assert (call["port"], call["method"], call["path"], call["query"], call["body"]) == (
        21000,
        "POST",
        "/v1/chat/completions",
        "stream=1",
        b'{"prompt": "oi"}',
    )
    assert relay.closed == 1


async def test_another_service_cannot_see_or_reach_a_session(client, fakes, relay, db_sessions):
    await registered(client)
    opened = (await open_session(client)).json()
    await register(
        client,
        authentik_client_id="outro",
        authentik_application="outro",
        name="outro",
        slurm_account="svc-outro",
    )
    other = service("outro")
    assert (await client.get(f"/v1/services/{opened['id']}", headers=other)).status_code == 404
    assert (await client.get(f"/v1/services/{opened['id']}/http/health", headers=other)).status_code == 404
    assert (await client.delete(f"/v1/services/{opened['id']}", headers=other)).status_code == 404
    assert (await client.get(f"/v1/services/{opened['id']}", headers=bearer(*ANA))).status_code in (401, 403)


async def running(client, slurm, relay, db_sessions, t0):
    await registered(client)
    opened = (await open_session(client)).json()
    [job_id] = slurm.jobs
    slurm.set_state(job_id, "RUNNING", start_time=t0)
    relay.up.add(21000)
    await follow(db_sessions, slurm, relay, t0)
    await follow(db_sessions, slurm, relay, t0)
    return opened["id"], job_id


async def test_an_idle_session_is_ended_and_its_cores_go_back(client, fakes, relay, db_sessions):
    _, slurm = fakes
    t0 = datetime.now(UTC)
    session_id, job_id = await running(client, slurm, relay, db_sessions, t0)
    await follow(db_sessions, slurm, relay, t0 + timedelta(minutes=14))
    assert slurm.jobs[job_id][2].state == "RUNNING"
    await follow(db_sessions, slurm, relay, t0 + timedelta(minutes=15))
    assert slurm.jobs[job_id][2].state == "CANCELLED"
    ended = (await client.get(f"/v1/services/{session_id}", headers=service())).json()
    assert (ended["state"], ended["end_reason"]) == ("ended", "idle")
    assert (await hooks(db_sessions))[-1]["reason"] == "idle"
    # Ended, its port is free for the next session.
    assert (await open_session(client)).status_code == 201
    assert slurm.jobs[max(slurm.jobs)][0].environment["SERVICE_PORT"] == "21000"


async def test_a_relayed_call_keeps_the_session_alive(client, fakes, relay, db_sessions):
    _, slurm = fakes
    t0 = datetime.now(UTC)
    session_id, job_id = await running(client, slurm, relay, db_sessions, t0)
    async with db_sessions() as db:
        await db.execute(
            text("UPDATE service_sessions SET last_activity_at = :at WHERE id = :id"),
            {"at": datetime.now(UTC) - timedelta(minutes=10), "id": session_id},
        )
        await db.commit()
    assert (
        await client.get(f"/v1/services/{session_id}/http/v1/models", headers=service())
    ).status_code == 200
    await follow(db_sessions, slurm, relay, datetime.now(UTC) + timedelta(minutes=10))
    assert slurm.jobs[job_id][2].state == "RUNNING"


async def test_the_period_the_client_and_a_service_that_never_answers_end_it(
    client, fakes, relay, db_sessions
):
    _, slurm = fakes
    t0 = datetime.now(UTC)
    session_id, job_id = await running(client, slurm, relay, db_sessions, t0)
    slurm.set_state(job_id, "TIMEOUT")
    await follow(db_sessions, slurm, relay, t0 + timedelta(minutes=60))
    assert (await client.get(f"/v1/services/{session_id}", headers=service())).json()[
        "end_reason"
    ] == "period"

    second = (await open_session(client)).json()
    assert (await client.delete(f"/v1/services/{second['id']}", headers=service())).status_code == 204
    second_job = max(slurm.jobs)
    assert slurm.jobs[second_job][2].state == "CANCELLED"
    assert (await client.get(f"/v1/services/{second['id']}", headers=service())).json()[
        "end_reason"
    ] == "client"

    third = (await open_session(client)).json()
    third_job = max(slurm.jobs)
    relay.up.clear()
    slurm.set_state(third_job, "RUNNING", start_time=t0)
    await follow(db_sessions, slurm, relay, t0)
    await follow(db_sessions, slurm, relay, t0 + timedelta(minutes=31))
    assert slurm.jobs[third_job][2].state == "CANCELLED"
    assert (await client.get(f"/v1/services/{third['id']}", headers=service())).json()[
        "end_reason"
    ] == "failed"


async def test_a_service_that_stops_answering_is_a_bad_gateway(client, fakes, relay, db_sessions):
    _, slurm = fakes
    session_id, _ = await running(client, slurm, relay, db_sessions, datetime.now(UTC))
    relay.fail = True
    reply = await client.get(f"/v1/services/{session_id}/http/v1/models", headers=service())
    assert (reply.status_code, reply.json()["code"]) == (502, "service_unreachable")


async def test_a_body_too_large_is_refused_before_the_service(client, fakes, relay, db_sessions):
    _, slurm = fakes
    session_id, _ = await running(client, slurm, relay, db_sessions, datetime.now(UTC))
    big = b"x" * (16 * 1024 * 1024 + 1)
    reply = await client.post(f"/v1/services/{session_id}/http/v1/x", content=big, headers=service())
    assert reply.status_code == 422 and relay.calls == []


async def test_the_relay_goes_only_to_its_node_and_keeps_credentials():
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)

        async def body():
            yield b"ok"

        # A stream, as from the network: bytes content would arrive already read.
        return httpx.Response(
            200, headers={"set-cookie": "x=1", "content-type": "text/plain"}, content=body()
        )

    relay = HttpServiceRelay("exec-node", transport=httpx.MockTransport(answer))
    headers = [
        ("authorization", "Bearer do-servico"),
        ("cookie", "s=1"),
        ("host", "evil.example"),
        ("x-forwarded-for", "1.2.3.4"),
        ("content-type", "application/json"),
    ]
    for path in ("/v1/models", "//evil.example/x", "/@evil.example/x"):
        reply = await relay.send(21005, "POST", path, "a=1", headers, b"{}")
        body = b"".join([chunk async for chunk in reply.body])
        await reply.close()
        assert body == b"ok"
        assert ("set-cookie", "x=1") not in reply.headers
    for request in seen:
        assert (request.url.host, request.url.port) == ("exec-node", 21005)
        assert "authorization" not in request.headers and "cookie" not in request.headers
        assert "x-forwarded-for" not in request.headers
        assert request.headers["content-type"] == "application/json"


async def test_the_admin_sees_service_sessions_in_the_queue_the_server_and_the_history(
    client, fakes, relay, db_sessions
):
    _, slurm = fakes
    await registered(client)
    session_id = (await open_session(client)).json()["id"]
    slurm.set_state(max(slurm.jobs), "PENDING", start_time=datetime.now(UTC) + timedelta(hours=1))
    await follow(db_sessions, slurm, relay, datetime.now(UTC))

    [queued] = (await client.get("/v1/admin/queue", headers=bearer(**ADMIN))).json()["services"]
    assert (queued["id"], queued["service"], queued["state"], queued["cpus"]) == (
        session_id,
        "trem-ia",
        "queued",
        18,
    )
    assert queued["expected_start"] is not None
    server = (await client.get("/v1/admin/server", headers=bearer(**ADMIN))).json()
    assert server["services_by_state"] == {"queued": 1}

    end = await client.post(f"/v1/admin/service-sessions/{session_id}/end", headers=bearer(**ADMIN))
    assert end.status_code == 204
    assert (await client.get("/v1/admin/queue", headers=bearer(**ADMIN))).json()["services"] == []
    assert (await hooks(db_sessions))[-1]["reason"] == "admin"

    [line] = (
        await client.get("/v1/admin/history", params={"kind": "service"}, headers=bearer(**ADMIN))
    ).json()
    assert (line["id"], line["what"], line["service"], line["end_reason"]) == (
        session_id,
        "service_session",
        "trem-ia",
        "admin",
    )
    assert (
        await client.post(f"/v1/admin/service-sessions/{session_id}/end", headers=bearer(*ANA))
    ).status_code == 403


async def test_the_admin_is_told_live_when_a_service_session_moves(client, fakes, relay, db_sessions):
    _, slurm = fakes
    await registered(client)

    async def told() -> list[str]:
        async with db_sessions() as db:
            rows = await db.execute(
                text(
                    "SELECT payload->>'what' FROM events_outbox "
                    "WHERE type = 'admin.queue_changed' ORDER BY id"
                )
            )
            return [row[0] for row in rows]

    await open_session(client)
    assert await told() == ["service_sessions"]
    # An idle-clock touch is not news; a state change is.
    async with db_sessions() as db:
        await db.execute(text("UPDATE service_sessions SET last_activity_at = now()"))
        await db.commit()
    assert await told() == ["service_sessions"]
    slurm.set_state(max(slurm.jobs), "RUNNING")
    await follow(db_sessions, slurm, relay, datetime.now(UTC))
    assert await told() == ["service_sessions", "service_sessions"]
