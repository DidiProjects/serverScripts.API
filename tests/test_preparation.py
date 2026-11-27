"""Package preparation (roadmap 3.5): lists per project, the prep job before the IDE, and a session
that opens even when some packages failed."""

import json
import uuid

from sqlalchemy import text

from tests.conftest import bearer
from tests.test_sessions import ANA, ask

GROUPS = ANA[1]


async def set_default(db_sessions, runtime, packages):
    async with db_sessions() as db:
        await db.execute(
            text(
                "INSERT INTO package_lists (project_id, runtime, packages) "
                "VALUES (NULL, :r, CAST(:p AS jsonb))"
            ),
            {"r": runtime, "p": json.dumps(packages)},
        )
        await db.commit()


async def test_project_lists_fall_back_to_the_defaults(client, fakes, db_sessions, project):
    await set_default(db_sessions, "r", ["data.table"])
    lists = (await client.get("/v1/projects/painel/packages", headers=bearer(*ANA))).json()
    assert lists == {"r": ["data.table"], "python": [], "node": []}
    put = await client.put(
        "/v1/projects/painel/packages/python",
        json={"packages": ["pandas", "numpy==2.1.0", "pandas", " "]},
        headers=bearer(*ANA),
    )
    assert put.json() == {"r": ["data.table"], "python": ["pandas", "numpy==2.1.0"], "node": []}
    assert (await client.get("/v1/package-defaults", headers=bearer(*ANA))).json()["python"] == []


async def test_invalid_names_are_refused_before_anything_runs(client, fakes, project):
    bad = await client.put(
        "/v1/projects/painel/packages/r",
        json={"packages": ["ggplot2", "--index-url=x", "fable@0.4.1"]},
        headers=bearer(*ANA),
    )
    assert bad.status_code == 422
    assert bad.json()["packages"] == {"r": ["--index-url=x", "fable@0.4.1"]}
    request = await client.post(
        "/v1/sessions", json=ask(packages={"python": ["ok", "rm -rf /"]}), headers=bearer(*ANA)
    )
    assert (request.status_code, request.json()["code"]) == (422, "invalid_request")


async def test_a_session_with_packages_prepares_first_then_opens_with_its_failures(
    client, fakes, prep_status, project
):
    hub, slurm = fakes
    created = await client.post(
        "/v1/sessions",
        json=ask(ide="rstudio", packages={"r": ["jsonlite", "nope"], "python": ["six"]}),
        headers=bearer(*ANA),
    )
    session = created.json()
    assert (session["state"], session["preparation"]["state"]) == ("preparing", "running")
    assert ("ana", "painel") not in hub.servers  # the IDE waits for the preparation
    prep_id = next(iter(slurm.jobs))
    spec, user, _ = slurm.jobs[prep_id]
    assert (spec.partition, spec.account, spec.cpus, spec.time_limit_minutes, user) == (
        "prep",
        "proj-painel",
        2,
        30,
        "ana",
    )
    assert spec.environment == {
        "PREP_PROJECT": "painel",
        "PREP_SESSION": session["id"],
        "PREP_IDE": "rstudio",
        "PREP_R": "jsonlite nope",
        "PREP_PYTHON": "six",
        "PREP_NODE": "",
    }
    assert spec.standard_output == f"/srv/exec/prep-logs/painel/{session['id']}.log"

    key = ("painel", uuid.UUID(session["id"]))
    prep_status.files[key] = {"state": "running", "total": 3, "installed": 1, "failed": []}
    running = (await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))).json()
    assert running["preparation"] == {"state": "running", "total": 3, "installed": 1, "failed": []}

    prep_status.files[key] = {
        "state": "partial",
        "total": 3,
        "installed": 2,
        "failed": [{"runtime": "r", "package": "nope", "reason": "installer failed"}],
    }
    slurm.set_state(prep_id, "COMPLETED")
    queued = (await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))).json()
    assert queued["state"] == "queued"
    assert queued["preparation"] == {
        "state": "partial",
        "total": None,
        "installed": None,
        "failed": [{"runtime": "r", "package": "nope", "reason": "installer failed"}],
    }
    assert hub.options[("ana", "painel")]["ide"] == "rstudio"


async def test_a_preparation_that_dies_still_opens_the_session(client, fakes, prep_status, project):
    hub, slurm = fakes
    session = (
        await client.post("/v1/sessions", json=ask(packages={"python": ["six"]}), headers=bearer(*ANA))
    ).json()
    slurm.set_state(next(iter(slurm.jobs)), "TIMEOUT")
    after = (await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))).json()
    assert (after["state"], after["preparation"]["state"]) == ("queued", "failed")
    assert ("ana", "painel") in hub.servers


async def test_cancelling_while_preparing_stops_the_prep_job(client, fakes, project):
    _, slurm = fakes
    session = (
        await client.post("/v1/sessions", json=ask(packages={"python": ["six"]}), headers=bearer(*ANA))
    ).json()
    cancelled = (await client.post(f"/v1/sessions/{session['id']}/end", headers=bearer(*ANA))).json()
    assert cancelled["state"] == "cancelled"
    assert slurm.jobs[next(iter(slurm.jobs))][2].state == "CANCELLED"


async def test_without_packages_the_ide_starts_at_once(client, fakes, project):
    hub, _ = fakes
    session = (await client.post("/v1/sessions", json=ask(), headers=bearer(*ANA))).json()
    assert (session["state"], session["preparation"]) == ("queued", None)
    assert ("ana", "painel") in hub.servers
