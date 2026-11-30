"""Roadmap 6.4: the default package lists and the IDE images are the admin's; internet access per
project is changed by the admin only."""

from sqlalchemy import text

from app.core.config import get_settings
from tests.conftest import ADMIN_GROUP, bearer

ADMIN = {"username": "root", "groups": [ADMIN_GROUP], "mfa": True}
ANA = ("ana", ["exec-proj-painel"])


def admin():
    return bearer(**ADMIN)


async def test_the_default_lists_are_the_admin_s(client, project, db_sessions):
    reply = await client.put(
        "/v1/admin/package-defaults/r", json={"packages": ["data.table", "dplyr", "dplyr"]}, headers=admin()
    )
    assert reply.status_code == 200, reply.text
    assert reply.json()["r"] == ["data.table", "dplyr"]
    assert (await client.get("/v1/package-defaults", headers=bearer(*ANA))).json()["r"] == [
        "data.table",
        "dplyr",
    ]
    # A project without its own list starts with the default.
    assert (await client.get("/v1/projects/painel/packages", headers=bearer(*ANA))).json()["r"] == [
        "data.table",
        "dplyr",
    ]
    async with db_sessions() as db:
        details = await db.scalar(
            text("SELECT details FROM audit_events WHERE action = 'packages.defaults_changed'")
        )
    assert details == {"runtime": "r", "count": 2}

    bad = await client.put("/v1/admin/package-defaults/python", json={"packages": ["../x"]}, headers=admin())
    assert (bad.status_code, bad.json()["code"]) == (422, "invalid_request")
    member = await client.put("/v1/admin/package-defaults/r", json={"packages": []}, headers=bearer(*ANA))
    assert member.status_code == 403


async def test_the_images_the_platform_runs(client, monkeypatch):
    monkeypatch.setattr(
        get_settings(), "IDE_IMAGES", {"rstudio": "reg/ide-rstudio:abc", "jupyter": "reg/ide-jupyter:abc"}
    )
    reply = await client.get("/v1/admin/images", headers=admin())
    assert reply.json() == [
        {"ide": "jupyter", "image": "reg/ide-jupyter:abc"},
        {"ide": "rstudio", "image": "reg/ide-rstudio:abc"},
    ]


def test_only_admin_routes_take_internet_access(app):
    """No route outside /v1/admin accepts a body with internet_access."""
    spec = app.openapi()
    schemas = spec["components"]["schemas"]
    for path, methods in spec["paths"].items():
        for operation in methods.values():
            ref = (
                operation.get("requestBody", {})
                .get("content", {})
                .get("application/json", {})
                .get("schema", {})
            ).get("$ref")
            if ref and "internet_access" in schemas[ref.rsplit("/", 1)[-1]].get("properties", {}):
                assert path.startswith("/v1/admin/"), path
