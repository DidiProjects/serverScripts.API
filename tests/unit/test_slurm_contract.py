"""The Slurm client against slurmrestd's own OpenAPI document (docs/ARQUITETURA.md, tests): every
call the client makes goes to a path and method the document has, every field it sends exists in
the request schema with a compatible type, and every field it reads exists in the response schema.

tests/contracts/slurm-openapi.json is `slurmrestd --generate-openapi-spec` of the Slurm in
serverScripts.INFRA's images/slurm (26.05.6, plugins v0.0.45); docs/INTEGRACOES.md, section 1,
has the command to regenerate it when that Slurm changes.
"""

import json
import re
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.integrations.slurm.client import SlurmClient
from app.integrations.slurm.port import JobSpec

SPEC = json.loads((Path(__file__).parents[1] / "contracts" / "slurm-openapi.json").read_text("utf-8"))

JOB = JobSpec(
    name="ide-painel",
    script="#!/bin/bash\nexec true",
    partition="ide",
    qos="normal",
    account="proj-painel",
    cpus=2,
    time_limit_minutes=60,
    working_directory="/tmp",  # noqa: S108  (the job's cwd on the node)
    standard_output="/dev/null",
    environment={"A": "1"},
)


def resolve(schema: dict[str, Any]) -> dict[str, Any]:
    while "$ref" in schema:
        node: Any = SPEC
        for part in schema["$ref"].removeprefix("#/").split("/"):
            node = node[part]
        schema = node
    return schema


def operation(method: str, path: str) -> dict[str, Any]:
    """The document's operation for a concrete path (templates like /job/{job_id} match)."""
    for template, item in SPEC["paths"].items():
        pattern = "^" + re.sub(r"\{[^}]+\}", "[^/]+", template.rstrip("/")) + "/?$"
        if re.match(pattern, path) and method.lower() in item:
            return item[method.lower()]
    raise AssertionError(f"slurmrestd has no {method} {path}")


TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
}


def check_value(value: Any, schema: dict[str, Any], where: str) -> None:
    """The value fits the schema: known keys only, and a compatible type at each level."""
    # Slurm documents these as arrays but parses a comma-separated string too: the INFRA queue test
    # creates reservations with "node_list": "exec-node" against the real slurmrestd.
    if isinstance(value, str) and schema.get("$ref", "").endswith(("_csv_string", "_hostlist_string")):
        return
    schema = resolve(schema)
    for key in ("oneOf", "anyOf"):
        if key in schema:
            failures = []
            for option in schema[key]:
                try:
                    check_value(value, option, where)
                    return
                except AssertionError as error:
                    failures.append(str(error))
            raise AssertionError(f"{where}: fits none of {key}: {failures}")
    for part in schema.get("allOf", []):
        check_value(value, part, where)
    kind = schema.get("type")
    if kind is None:
        return
    expected = TYPES[kind]
    assert isinstance(value, expected) and not (kind in ("integer", "number") and isinstance(value, bool)), (
        f"{where}: {value!r} is not {kind}"
    )
    if kind == "object":
        properties = schema.get("properties")
        if properties is None:
            return
        for key, item in value.items():
            assert key in properties, f"{where}.{key} is not in slurmrestd's schema"
            check_value(item, properties[key], f"{where}.{key}")
    if kind == "array" and "items" in schema:
        for index, item in enumerate(value):
            check_value(item, schema["items"], f"{where}[{index}]")


def request_schema(op: dict[str, Any]) -> dict[str, Any]:
    content = op["requestBody"]["content"]
    return content.get("application/json", next(iter(content.values())))["schema"]


def response_schema(op: dict[str, Any]) -> dict[str, Any]:
    content = op["responses"]["200"]["content"]
    return content.get("application/json", next(iter(content.values())))["schema"]


def has_path(schema: dict[str, Any], path: str) -> bool:
    """A field the client reads: dotted, with [] for array items (jobs[].exit_code.signal.id)."""
    schema = resolve(schema)
    if not path:
        return True
    head, _, rest = path.partition(".")
    if head.endswith("[]"):
        head = head[:-2]
        if head:
            props = resolve(schema).get("properties") or {}
            if head not in props:
                return False
            schema = resolve(props[head])
        return "items" in schema and has_path(schema["items"], rest)
    props = schema.get("properties") or {}
    return head in props and has_path(props[head], rest)


def recording_client(replies: dict[str, Any]) -> tuple[SlurmClient, list[tuple[str, str, Any, dict]]]:
    """A client whose every request is checked against the document as it is made; `replies`
    answers by path suffix."""
    calls: list[tuple[str, str, Any, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        op = operation(request.method, path)
        body = json.loads(request.content) if request.content else None
        if body is not None:
            check_value(body, request_schema(op), f"{request.method} {path}")
        known = {p["name"] for p in op.get("parameters", []) if p.get("in") == "query"}
        for name in request.url.params:
            assert name in known, f"{request.method} {path}: no query parameter {name}"
        calls.append((request.method, path, body, dict(request.url.params)))
        reply = next((v for k, v in replies.items() if path.endswith(k)), {})
        return httpx.Response(200, json={"errors": [], "warnings": [], **reply})

    client = SlurmClient(
        "http://slurmrestd:6820", b"k" * 32, "scripts-api", transport=httpx.MockTransport(handler)
    )
    return client, calls


NODES = {"/nodes/": {"nodes": [{"name": "exec-node", "cpus": 16, "partitions": ["ide"]}]}}


async def test_every_call_and_body_is_in_slurmrestd_s_document():
    client, calls = recording_client(
        {
            "/job/submit": {"job_id": 7},
            **NODES,
            # One person to remove, so the DELETE is made too.
            "/associations/": {"associations": [{"account": "proj-painel", "user": "bruno"}]},
        }
    )
    await client.submit(JOB, "ana")
    await client.submit(replace(JOB, gpus=1), "scripts-svc")
    await client.get_job(7, "ana")
    await client.cancel(7, "ana")
    await client.list_jobs(since=datetime(2026, 12, 1, tzinfo=UTC))
    await client.reservations()
    await client.partition_size("ide")
    await client.free_gpus("svc")
    await client.create_reservation("s-1", "ana", datetime(2026, 12, 2, tzinfo=UTC), 120, 4, "ide")
    await client.create_reservation(
        "llm-1", None, datetime(2026, 12, 2, tzinfo=UTC), 60, 8, "ide", account="svc"
    )
    await client.delete_reservation("s-1")
    await client.set_time_limit(7, 90)
    await client.set_cpus(7, 4, 4697, "ana")
    await client.set_comment(7, "idle")
    await client.job_usage(7)
    await client.set_nodes_state("ide", "DRAIN", "maintenance")
    await client.set_qos(7, "alta")
    await client.classes()
    await client.set_class_cpus("fundo", 8)
    await client.set_class_cpus("fundo", None)
    await client.ensure_account("proj-painel", "painel")
    await client.set_account_users("proj-painel", {"ana"})
    await client.close()
    made = {(method, re.sub(r"/(7|s-1|exec-node)$", "/{id}", path)) for method, path, _, _ in calls}
    assert len(made) == 17, made


# Every field the client reads (client.py: _job, _usage, reservations, _partition_nodes, classes).
READS = [
    ("POST", "/slurm/v0.0.45/job/submit", ["job_id"]),
    (
        "GET",
        "/slurm/v0.0.45/job/1",
        [
            "jobs[].job_id",
            "jobs[].job_state",
            "jobs[].user_name",
            "jobs[].partition",
            "jobs[].start_time.number",
            "jobs[].end_time.number",
            "jobs[].comment",
            "jobs[].exit_code.return_code.number",
            "jobs[].exit_code.signal.id.number",
            "jobs[].cpus.number",
            "jobs[].qos",
        ],
    ),
    ("GET", "/slurm/v0.0.45/jobs/", ["jobs[].job_id", "jobs[].job_state"]),
    (
        "GET",
        "/slurm/v0.0.45/reservations/",
        [
            "reservations[].name",
            "reservations[].start_time.number",
            "reservations[].end_time.number",
            "reservations[].core_count",
        ],
    ),
    (
        "GET",
        "/slurm/v0.0.45/nodes/",
        [
            "nodes[].name",
            "nodes[].cpus",
            "nodes[].partitions",
            "nodes[].state",
            "nodes[].gres",
            "nodes[].gres_used",
        ],
    ),
    ("GET", "/slurmdb/v0.0.45/associations/", ["associations[].user"]),
    (
        "GET",
        "/slurmdb/v0.0.45/job/1",
        [
            "jobs[].time.elapsed",
            "jobs[].time.total.seconds",
            "jobs[].time.total.microseconds",
            "jobs[].steps[].tres.requested.max[].type",
            "jobs[].steps[].tres.requested.max[].count",
        ],
    ),
    (
        "GET",
        "/slurmdb/v0.0.45/qos/",
        [
            "qos[].name",
            "qos[].priority.number",
            "qos[].limits.max.tres.total[].type",
            "qos[].limits.max.tres.total[].count",
        ],
    ),
]


@pytest.mark.parametrize(("method", "path", "fields"), READS, ids=[f"{m} {p}" for m, p, _ in READS])
def test_every_field_read_is_in_the_response(method, path, fields):
    schema = response_schema(operation(method, path))
    missing = [field for field in fields if not has_path(schema, field)]
    assert not missing, f"{method} {path}: not in slurmrestd's response: {missing}"


def test_the_checker_catches_a_field_slurmrestd_does_not_have():
    op = operation("POST", "/slurm/v0.0.45/job/submit")
    with pytest.raises(AssertionError, match="cpus_per_tsk"):
        check_value({"job": {"cpus_per_tsk": 2}}, request_schema(op), "submit")
    with pytest.raises(AssertionError, match="is not integer"):
        check_value({"job": {"cpus_per_task": "2"}}, request_schema(op), "submit")
    assert not has_path(response_schema(op), "jobid")
    qos = operation("POST", "/slurmdb/v0.0.45/qos/")
    with pytest.raises(AssertionError, match="totl"):
        check_value(
            {"qos": [{"name": "f", "limits": {"max": {"tres": {"totl": []}}}}]}, request_schema(qos), "qos"
        )
