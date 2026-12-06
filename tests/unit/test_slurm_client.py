"""The slurmrestd client (roadmap 3.2), against a mocked HTTP layer shaped like v0.0.45."""

import json
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import httpx
import jwt
import pytest

from app.integrations.slurm.client import SlurmClient
from app.integrations.slurm.jwt import slurm_token
from app.integrations.slurm.port import JobSpec, SlurmError
from tests.fakes.slurm import FakeSlurm

KEY = b"k" * 32
SPEC = JobSpec(
    name="prep-painel",
    script="#!/bin/bash\nexec /usr/local/libexec/exec/prep.sh",
    partition="prep",
    qos="normal",
    account="proj-painel",
    cpus=2,
    time_limit_minutes=30,
    working_directory="/tmp",  # noqa: S108  (the job's cwd on the node)
    standard_output="/srv/exec/prep-logs/painel/s1.log",
    environment={"PREP_PROJECT": "painel", "PREP_R": "jsonlite data.table"},
)


def client_with(handler) -> SlurmClient:
    return SlurmClient("http://slurmrestd:6820", KEY, "scripts-api", transport=httpx.MockTransport(handler))


def test_token_is_short_lived_and_names_the_person():
    claims = jwt.decode(
        slurm_token(KEY, "ana", now=1000), KEY, algorithms=["HS256"], options={"verify_exp": False}
    )
    assert claims == {"iat": 1000, "exp": 1060, "sun": "ana"}


async def test_submit_as_the_person_with_the_infra_body():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["headers"] = request.headers
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"job_id": 4242, "errors": [], "warnings": []})

    client = client_with(handler)
    assert await client.submit(SPEC, "ana") == 4242
    await client.close()
    assert seen["path"] == "/slurm/v0.0.45/job/submit"
    assert seen["headers"]["X-SLURM-USER-NAME"] == "ana"
    token = jwt.decode(seen["headers"]["X-SLURM-USER-TOKEN"], KEY, algorithms=["HS256"])
    assert token["sun"] == "ana" and token["exp"] - time.time() <= 60
    job = seen["body"]["job"]
    assert (job["script"], job["partition"], job["account"], job["cpus_per_task"]) == (
        SPEC.script,
        "prep",
        "proj-painel",
        2,
    )
    assert job["time_limit"] == {"set": True, "number": 30}
    assert "PREP_R=jsonlite data.table" in job["environment"] and "PATH=/usr/bin:/bin" in job["environment"]


async def test_errors_in_a_200_body_are_failures():
    def handler(request):
        return httpx.Response(
            200, json={"errors": [{"error_number": 1007, "description": "Protocol authentication error"}]}
        )

    client = client_with(handler)
    with pytest.raises(SlurmError, match="1007"):
        await client.submit(SPEC, "ana")
    await client.close()


async def test_get_job_maps_v0045_fields_and_a_gone_job_is_none():
    def handler(request):
        if request.url.path.endswith("/job/7"):
            return httpx.Response(
                200,
                json={
                    "jobs": [
                        {
                            "job_id": 7,
                            "job_state": ["RUNNING"],
                            "user_name": "ana",
                            "partition": "ide",
                            "start_time": {"set": True, "infinite": False, "number": 1764244800},
                            "end_time": {"set": True, "infinite": False, "number": 1764259200},
                            "comment": "exec-idle:1764250000",
                            "exit_code": {
                                "return_code": {"set": True, "number": 0},
                                "signal": {"id": {"set": True, "number": 0}},
                            },
                        }
                    ],
                    "errors": [],
                },
            )
        return httpx.Response(
            500, json={"errors": [{"error_number": 2017, "description": "Invalid job id specified"}]}
        )

    client = client_with(handler)
    job = await client.get_job(7, "ana")
    assert (job.state, job.user, job.partition, job.comment, job.exit_code) == (
        "RUNNING",
        "ana",
        "ide",
        "exec-idle:1764250000",
        "0:0",
    )
    assert job.start_time == datetime(2025, 11, 27, 12, 0, tzinfo=UTC)
    assert await client.get_job(8, "ana") is None
    await client.close()


async def test_list_is_the_operator_s():
    seen = {}

    def handler(request):
        seen["user"] = request.headers["X-SLURM-USER-NAME"]
        seen["params"] = dict(request.url.params)
        return httpx.Response(200, json={"jobs": [{"job_id": 1, "job_state": ["PENDING"]}], "errors": []})

    client = client_with(handler)
    jobs = await client.list_jobs(datetime(2026, 11, 27, tzinfo=UTC))
    await client.close()
    assert seen == {"user": "scripts-api", "params": {"update_time": "1795737600"}}
    assert [(j.job_id, j.state, j.start_time) for j in jobs] == [(1, "PENDING", None)]


async def test_fake_keeps_people_to_their_jobs():
    slurm = FakeSlurm()
    job_id = await slurm.submit(SPEC, "ana")
    assert (await slurm.get_job(job_id, "ana")).state == "PENDING"
    with pytest.raises(SlurmError):
        await slurm.cancel(job_id, "bia")
    await slurm.cancel(job_id, "ana")
    assert (await slurm.get_job(job_id, "ana")).state == "CANCELLED"


async def test_reservations_and_node_cores_are_read_as_the_operator():
    seen = []

    def number(value):
        return {"set": True, "infinite": False, "number": value}

    def handler(request):
        seen.append((request.url.path, request.headers["X-SLURM-USER-NAME"]))
        if request.url.path.endswith("/reservations/"):
            return httpx.Response(
                200,
                json={
                    "reservations": [
                        {
                            "name": "s-1",
                            "start_time": number(1796000000),
                            "end_time": number(1796007200),
                            "core_count": 4,
                            "users": "ana",
                        },
                        {
                            "name": "broken",
                            "start_time": number(0),
                            "end_time": number(1796007200),
                            "core_count": 2,
                        },
                    ],
                    "errors": [],
                },
            )
        return httpx.Response(
            200,
            json={
                "nodes": [
                    {
                        "name": "node1",
                        "cpus": 22,
                        "real_memory": 103334,
                        "partitions": ["ide", "ide-net", "prep"],
                    },
                    {"name": "gpu", "cpus": 8, "real_memory": 64000, "partitions": ["llm"]},
                ],
                "errors": [],
            },
        )

    client = client_with(handler)
    reservations = await client.reservations()
    size = await client.partition_size("ide")
    await client.close()
    assert [(r.name, r.cpus, r.end - r.start) for r in reservations] == [("s-1", 4, timedelta(hours=2))]
    # The partitions' MaxMemPerCPU is NODE_MEMORY_MB / NODE_CPUS (INFRA images/slurm/entrypoint.sh).
    assert (size.cpus, size.memory_mb, size.memory_mb_per_cpu) == (22, 103334, 4697)
    assert seen == [("/slurm/v0.0.45/reservations/", "scripts-api"), ("/slurm/v0.0.45/nodes/", "scripts-api")]


async def test_new_cores_for_a_pending_job_bring_their_memory_and_per_node_minimum():
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path, request.headers["X-SLURM-USER-NAME"], request.content))
        return httpx.Response(200, json={"errors": []})

    client = client_with(handler)
    await client.set_cpus(27, 4, 2486, "vittorfp")
    await client.close()
    # Job 27 (2026-12-04) went from 16 to 4 cores with cpus_per_task alone and kept MinCPUsNode=16
    # and 16 cores' memory: it never fit the node.
    assert [(m, p, u) for m, p, u, _ in seen] == [("POST", "/slurm/v0.0.45/job/27", "vittorfp")]
    assert json.loads(seen[0][3]) == {
        "cpus_per_task": 4,
        "minimum_cpus": 4,
        "minimum_cpus_per_node": 4,
        "memory_per_cpu": {"set": True, "infinite": False, "number": 2486},
    }


async def test_a_reservation_is_the_body_the_infra_queue_test_sends():
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path, request.headers["X-SLURM-USER-NAME"], request.content))
        if request.url.path.endswith("/nodes/"):
            return httpx.Response(
                200, json={"nodes": [{"name": "exec-node", "cpus": 16, "partitions": ["ide"]}]}
            )
        if request.method == "DELETE" and request.url.path.endswith("/gone"):
            return httpx.Response(
                200, json={"errors": [{"error_number": 2050, "description": "Reservation not found"}]}
            )
        return httpx.Response(200, json={"errors": []})

    client = client_with(handler)
    start = datetime(2026, 12, 1, 13, 0, tzinfo=UTC)
    await client.create_reservation("sess-abc", "ana", start, 120, 4, "ide")
    await client.delete_reservation("sess-abc")
    await client.delete_reservation("gone")
    await client.close()
    posted = json.loads(seen[1][3])
    assert posted == {
        "name": "sess-abc",
        "users": ["ana"],
        "node_list": "exec-node",
        "core_count": {"set": True, "number": 4},
        "start_time": {"set": True, "number": int(start.timestamp())},
        "duration": {"set": True, "number": 120},
    }
    assert [(m, p, u) for m, p, u, _ in seen] == [
        ("GET", "/slurm/v0.0.45/nodes/", "scripts-api"),
        ("POST", "/slurm/v0.0.45/reservation", "scripts-api"),
        ("DELETE", "/slurm/v0.0.45/reservation/sess-abc", "scripts-api"),
        ("DELETE", "/slurm/v0.0.45/reservation/gone", "scripts-api"),
    ]


async def test_account_users_are_set_to_exactly_the_members():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        seen.append((request.method, request.url.path, dict(request.url.params), body))
        if request.method == "GET":
            current = [{"account": "proj-painel", "user": ""}, {"account": "proj-painel", "user": "bruno"}]
            return httpx.Response(200, json={"associations": current, "errors": []})
        if request.method == "DELETE":
            # slurmdbd keeps an association while its job runs: the sync goes on.
            return httpx.Response(200, json={"errors": [{"error_number": 1, "description": "Job(s) active"}]})
        # Adding what already exists: 304, no body (measured on slurmrestd 26.05).
        return httpx.Response(304)

    client = client_with(handler)
    await client.ensure_account("proj-painel", "painel")
    await client.set_account_users("proj-painel", {"ana", "marina"})
    await client.close()
    assert [(m, p.rsplit("/", 2)[-2]) for m, p, _, _ in seen] == [
        ("POST", "accounts_association"),
        ("GET", "associations"),
        ("POST", "users_association"),
        ("DELETE", "associations"),
    ]
    assert seen[0][3]["association_condition"] == {"accounts": ["proj-painel"], "clusters": ["exec"]}
    assert seen[2][3] == {
        "association_condition": {
            "accounts": ["proj-painel"],
            "users": ["ana", "marina"],
            "clusters": ["exec"],
        },
        "user": {},
    }
    assert seen[3][2] == {"account": "proj-painel", "user": "bruno", "cluster": "exec"}


async def test_a_gpu_job_asks_slurm_for_its_gpus_and_a_cpu_job_does_not():
    bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content)["job"])
        return httpx.Response(200, json={"job_id": 1, "errors": []})

    client = client_with(handler)
    await client.submit(replace(SPEC, gpus=2), "scripts-svc")
    await client.submit(SPEC, "scripts-svc")
    await client.close()
    assert bodies[0]["tres_per_job"] == "gres/gpu:2"
    assert "tres_per_job" not in bodies[1]


async def test_free_gpus_are_the_usable_nodes_gpus_not_in_use():
    nodes = [
        {
            "name": "a",
            "partitions": ["svc"],
            "state": ["MIXED"],
            "gres": "gpu:gtx1660:2(S:0)",
            "gres_used": "gpu:gtx1660:1(IDX:0)",
        },
        {
            "name": "b",
            "partitions": ["svc"],
            "state": ["IDLE"],
            "gres": "gpu:1",
            "gres_used": "gpu:0(IDX:N/A)",
        },
        {"name": "c", "partitions": ["svc"], "state": ["IDLE", "DRAIN"], "gres": "gpu:4", "gres_used": ""},
        {"name": "d", "partitions": ["ide"], "state": ["IDLE"], "gres": "gpu:4", "gres_used": ""},
        {"name": "e", "partitions": ["svc"], "state": ["IDLE"], "gres": "", "gres_used": ""},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"nodes": nodes, "errors": []})

    client = client_with(handler)
    assert await client.free_gpus("svc") == 2
    await client.close()
