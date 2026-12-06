"""Sessions "as soon as possible" (roadmap 3.3), against the hub and Slurm fakes."""

from sqlalchemy import text

from tests.conftest import add_member, add_project, bearer

ANA = ("ana", [])
BIA = ("bia", [])


def ask(**changes):
    return {"project": "painel", "ide": "jupyter", "cpus": 2, "hours": 2, "mode": "asap", **changes}


async def test_asap_goes_from_queued_to_ready(client, fakes, project):
    hub, slurm = fakes
    created = await client.post("/v1/sessions", json=ask(), headers=bearer(*ANA))
    assert created.status_code == 201, created.text
    session = created.json()
    assert (session["state"], session["memory_mb"], session["internet"], session["owner"]) == (
        "queued",
        4914,
        False,
        "ana",
    )
    assert hub.options[("ana", "painel")] == {
        "ide": "jupyter",
        "cpus": 2,
        "hours": 2.0,
        "qos": "normal",
        "account": "proj-painel",
        "internet": False,
    }
    job_id = hub.servers[("ana", "painel")].job_id

    slurm.set_state(job_id, "RUNNING")
    starting = (await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))).json()
    assert (starting["state"], starting["ends_at"] is not None) == ("starting", True)

    hub.mark_ready("ana", "painel")
    ready = (await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))).json()
    assert ready["state"] == "ready"
    assert ready["open_url"].endswith("/user/ana/painel/")
    # The list, which the portal shows, carries the same address (it reads no hub).
    listed = (await client.get("/v1/sessions", params={"state": "active"}, headers=bearer(*ANA))).json()
    assert [s["open_url"] for s in listed["items"]] == [ready["open_url"]]


async def test_the_project_lock_names_who_holds_it(client, fakes, project):
    await client.post("/v1/sessions", json=ask(), headers=bearer(*ANA))
    refused = await client.post("/v1/sessions", json=ask(ide="rstudio"), headers=bearer(*BIA))
    assert refused.status_code == 409
    body = refused.json()
    assert (body["code"], body["locked_by"]) == ("project_locked", "Ana")
    assert "until" in body


async def test_limits_are_the_admin_s(client, fakes, project):
    too_big = await client.post("/v1/sessions", json=ask(cpus=64), headers=bearer(*ANA))
    assert (too_big.status_code, too_big.json()["code"]) == (422, "limit_exceeded")
    too_long = await client.post("/v1/sessions", json=ask(hours=20), headers=bearer(*ANA))
    assert too_long.json()["code"] == "limit_exceeded"
    scheduled = await client.post("/v1/sessions", json=ask(mode="scheduled"), headers=bearer(*ANA))
    assert scheduled.json()["code"] == "invalid_request"


async def test_a_person_s_session_gets_no_gpu_yet(client, fakes, project):
    _, slurm = fakes
    slurm.gpus["ide"] = 1
    refused = await client.post("/v1/sessions", json=ask(gpus=1), headers=bearer(*ANA))
    assert (refused.status_code, refused.json()["code"]) == (422, "limit_exceeded")
    assert refused.json()["gpus"] == [0, 0]
    assert slurm.jobs == {}
    assert (await client.post("/v1/sessions", json=ask(gpus=0), headers=bearer(*ANA))).status_code == 201


async def test_concurrent_sessions_per_person(client, fakes, db_sessions, project):
    for slug in ("um", "dois", "tres"):
        await add_project(db_sessions, slug)
        await add_member(db_sessions, slug, "ana")
    groups = []
    assert (
        await client.post("/v1/sessions", json=ask(project="um"), headers=bearer("ana", groups))
    ).status_code == 201
    assert (
        await client.post("/v1/sessions", json=ask(project="dois"), headers=bearer("ana", groups))
    ).status_code == 201
    third = await client.post("/v1/sessions", json=ask(project="tres"), headers=bearer("ana", groups))
    assert (third.status_code, third.json()["code"]) == (422, "too_many_sessions")


async def test_only_members_see_and_only_the_owner_ends(client, fakes, project):
    session = (await client.post("/v1/sessions", json=ask(), headers=bearer(*ANA))).json()
    outsider = await client.get(f"/v1/sessions/{session['id']}", headers=bearer("caio", []))
    assert outsider.status_code == 404
    assert (await client.post("/v1/sessions", json=ask(), headers=bearer("caio", []))).status_code == 404
    colleague = await client.post(f"/v1/sessions/{session['id']}/end", headers=bearer(*BIA))
    assert (colleague.status_code, colleague.json()["code"]) == (403, "forbidden")
    listed = (await client.get("/v1/sessions", headers=bearer(*BIA))).json()["items"]
    assert [s["id"] for s in listed] == [session["id"]]


async def test_ending_a_ready_session_waits_for_the_job(client, fakes, project):
    hub, slurm = fakes
    session = (await client.post("/v1/sessions", json=ask(), headers=bearer(*ANA))).json()
    job_id = hub.servers[("ana", "painel")].job_id
    slurm.set_state(job_id, "RUNNING")
    hub.mark_ready("ana", "painel")
    await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))

    ending = (await client.post(f"/v1/sessions/{session['id']}/end", headers=bearer(*ANA))).json()
    assert (ending["state"], ending["end_reason"]) == ("ending", "user")
    ended = (await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))).json()
    assert (ended["state"], ended["end_reason"]) == ("ended", "user")
    # When it really ended, before its planned end: the history shows the time used.
    assert ended["ended_at"] is not None and ended["ended_at"] < ended["ends_at"]
    assert ending["ended_at"] is None
    # The lock is free again.
    assert (await client.post("/v1/sessions", json=ask(), headers=bearer(*BIA))).status_code == 201


async def test_ending_a_queued_session_cancels_it(client, fakes, project):
    session = (await client.post("/v1/sessions", json=ask(), headers=bearer(*ANA))).json()
    cancelled = (await client.post(f"/v1/sessions/{session['id']}/end", headers=bearer(*ANA))).json()
    assert cancelled["state"] == "cancelled"


async def test_a_session_never_asks_for_more_cores_than_the_node_has(client, fakes, project):
    _, slurm = fakes
    # Production, 2026-12-04: the limit allowed 16 cores on a 14-core node; the job never started.
    slurm.node_cpus["ide"] = 4
    refused = await client.post("/v1/sessions", json=ask(cpus=6), headers=bearer(*ANA))
    assert (refused.status_code, refused.json()["code"], refused.json()["cpus"]) == (
        422,
        "limit_exceeded",
        [1, 4],
    )
    taken = await client.post("/v1/sessions", json=ask(cpus=4), headers=bearer(*ANA))
    assert (taken.status_code, taken.json()["memory_mb"]) == (201, 4 * 2457)


async def test_a_job_slurm_will_never_start_ends_the_session_and_tells_the_person(
    client, fakes, project, db_sessions
):
    hub, slurm = fakes
    session = (await client.post("/v1/sessions", json=ask(), headers=bearer(*ANA))).json()
    job_id = hub.servers[("ana", "painel")].job_id
    slurm.set_state(job_id, "PENDING", reason="Priority")
    waiting = (await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))).json()
    assert waiting["state"] == "queued"
    # Job 27, 2026-12-04: 8 h in BadConstraints, shown as "na fila".
    slurm.set_state(job_id, "PENDING", reason="BadConstraints")
    failed = (await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))).json()
    assert (failed["state"], failed["end_reason"]) == ("ended", "failed")
    assert slurm.jobs[job_id][2].state == "CANCELLED"
    async with db_sessions() as db:
        details = (
            await db.execute(text("SELECT details FROM audit_events WHERE action = 'session.never_starts'"))
        ).scalar_one()
    assert details == {"slurm_reason": "BadConstraints"}


async def test_a_failed_job_ends_the_session_as_failed(client, fakes, project):
    hub, slurm = fakes
    session = (await client.post("/v1/sessions", json=ask(), headers=bearer(*ANA))).json()
    slurm.set_state(hub.servers[("ana", "painel")].job_id, "FAILED")
    failed = (await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))).json()
    assert (failed["state"], failed["end_reason"]) == ("ended", "failed")


async def test_a_job_lost_early_is_a_platform_failure_and_one_out_of_time_is_the_time_limit(
    client, fakes, project
):
    hub, slurm = fakes
    for state, expected in (("CANCELLED", "failed"), ("TIMEOUT", "time_limit")):
        session = (await client.post("/v1/sessions", json=ask(), headers=bearer(*ANA))).json()
        job_id = hub.servers[("ana", "painel")].job_id
        slurm.set_state(job_id, "RUNNING")
        hub.mark_ready("ana", "painel")
        await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))
        # Gone from Slurm with hours left: a restart, a node lost; not the time asked for.
        slurm.set_state(job_id, state)
        ended = (await client.get(f"/v1/sessions/{session['id']}", headers=bearer(*ANA))).json()
        assert (ended["state"], ended["end_reason"]) == ("ended", expected), state


async def test_the_hub_refusing_ends_the_session_and_frees_the_lock(client, fakes, project):
    hub, _ = fakes
    hub.fail = True
    refused = await client.post("/v1/sessions", json=ask(), headers=bearer(*ANA))
    assert (refused.status_code, refused.json()["code"]) == (503, "platform_unavailable")
    hub.fail = False
    assert (await client.post("/v1/sessions", json=ask(), headers=bearer(*BIA))).status_code == 201


async def test_internet_is_the_person_s_choice_where_the_admin_allows_it(client, fakes, db_sessions, project):
    hub, _ = fakes
    # Not allowed for the project: asking for it is refused, and a session without it opens.
    refused = await client.post("/v1/sessions", json=ask(internet=True), headers=bearer(*ANA))
    assert (refused.status_code, refused.json()["code"]) == (422, "internet_not_allowed")
    async with db_sessions() as db:
        await db.execute(text("UPDATE projects SET internet_access = true WHERE slug = 'painel'"))
        await db.commit()
    # Allowed: off unless the person asks.
    plain = (await client.post("/v1/sessions", json=ask(), headers=bearer(*ANA))).json()
    assert plain["internet"] is False
    assert hub.options[("ana", "painel")]["internet"] is False
    await client.post(f"/v1/sessions/{plain['id']}/end", headers=bearer(*ANA))
    online = (await client.post("/v1/sessions", json=ask(internet=True), headers=bearer(*ANA))).json()
    assert online["internet"] is True
    assert hub.options[("ana", "painel")]["internet"] is True


async def test_requests_are_audited_without_names(client, fakes, db_sessions, project):
    await client.post("/v1/sessions", json=ask(), headers=bearer(*ANA))
    async with db_sessions() as db:
        actions = (await db.execute(text("SELECT action, target_kind FROM audit_events ORDER BY id"))).all()
    assert ("session.requested", "session") in actions


async def test_the_project_shows_who_holds_it(client, fakes, project):
    assert (await client.get("/v1/projects/painel", headers=bearer(*BIA))).json()["lock"] is None
    session = (await client.post("/v1/sessions", json=ask(), headers=bearer(*ANA))).json()
    lock = (await client.get("/v1/projects/painel", headers=bearer(*BIA))).json()["lock"]
    assert (lock["session_id"], lock["username"], lock["by"], lock["state"]) == (
        session["id"],
        "ana",
        "Ana",
        "queued",
    )
    assert lock["until"]
    await client.post(f"/v1/sessions/{session['id']}/end", headers=bearer(*ANA))
    assert (await client.get("/v1/projects/painel", headers=bearer(*BIA))).json()["lock"] is None


async def test_duration_comes_in_iso_8601_by_quarters_of_an_hour(client, fakes, project):
    hub, _ = fakes
    asked = ask(duration="PT3H15M")
    del asked["hours"]
    created = await client.post("/v1/sessions", json=asked, headers=bearer(*ANA))
    assert created.status_code == 201, created.text
    assert (created.json()["hours"], created.json()["duration"]) == (3.25, "PT3H15M")
    assert hub.options[("ana", "painel")]["hours"] == 3.25
    for wrong in ({"duration": "PT3H20M"}, {"duration": "PT2H", "hours": 2}, {"duration": "três horas"}):
        body = {k: v for k, v in ask(**wrong).items() if not (k == "hours" and "hours" not in wrong)}
        refused = await client.post("/v1/sessions", json=body, headers=bearer(*BIA))
        assert (refused.status_code, refused.json()["code"]) == (422, "invalid_request"), wrong


async def test_a_booked_start_without_its_offset_is_refused(client, fakes, project):
    naive = ask(mode="scheduled", start="2026-12-04T09:00:00")
    refused = await client.post("/v1/sessions", json=naive, headers=bearer(*ANA))
    assert (refused.status_code, refused.json()["code"]) == (422, "invalid_request")


async def test_availability_takes_a_duration(client, fakes, project):
    params = {"project": "painel", "cpus": 2}
    ok = await client.get(
        "/v1/sessions/availability", params={**params, "duration": "PT1H30M"}, headers=bearer(*ANA)
    )
    assert ok.status_code == 200, ok.text
    for wrong in ({"duration": "PT1H10M"}, {}, {"duration": "PT1H", "hours": 1}):
        refused = await client.get(
            "/v1/sessions/availability", params={**params, **wrong}, headers=bearer(*ANA)
        )
        assert (refused.status_code, refused.json()["code"]) == (422, "invalid_request"), wrong


async def test_me_gives_the_form_its_limits_as_durations(client, fakes, project):
    limits = (await client.get("/v1/me", headers=bearer(*ANA))).json()["limits"]
    assert limits["duration"] == [f"PT{limits['hours'][0]}H", f"PT{limits['hours'][1]}H"]
    assert limits["duration_default"].startswith("PT") and limits["cpus_default"] >= limits["cpus"][0]


async def test_a_terminal_session_is_asked_like_any_ide(client, fakes, project):
    hub, _ = fakes
    created = await client.post("/v1/sessions", json=ask(ide="terminal"), headers=bearer(*ANA))
    assert created.status_code == 201, created.text
    assert created.json()["ide"] == "terminal"
    assert hub.options[("ana", "painel")]["ide"] == "terminal"
    unknown = await client.post("/v1/sessions", json=ask(ide="emacs"), headers=bearer(*BIA))
    assert (unknown.status_code, unknown.json()["code"]) == (422, "invalid_request")
