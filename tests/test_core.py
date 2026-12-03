"""Config, JSON logs, request id and problem+json errors (roadmap 0.3)."""

import json
import logging

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.core import errors
from app.core.config import Settings, read_secret
from app.core.logging import JsonFormatter
from app.main import create_app

FILE_NAME = "relatorio-salarios-2026.xlsx"


class Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.setFormatter(JsonFormatter())
        self.lines: list[dict] = []

    def emit(self, record):
        self.lines.append(json.loads(self.format(record)))


@pytest.fixture
def app() -> FastAPI:
    app = create_app()

    @app.get("/test/files/{path:path}")
    async def file(path: str):
        return {"ok": True}

    @app.get("/test/items/{number}")
    async def item(number: int):
        return {"number": number}

    @app.get("/test/locked")
    async def locked():
        raise errors.ProjectLocked("Outra pessoa está com uma sessão neste projeto.", locked_by="Bruno")

    @app.get("/test/boom")
    async def boom():
        raise RuntimeError(f"failed to open /srv/exec/projects/x/{FILE_NAME}")

    return app


@pytest.fixture
def logs():
    capture = Capture()
    logger = logging.getLogger("app")
    logger.addHandler(capture)
    yield capture.lines
    logger.removeHandler(capture)


async def call(app, method, path, **kwargs):
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as client:
        return await client.request(method, path, **kwargs)


async def test_domain_error_is_problem_json_with_its_code(app):
    response = await call(app, "GET", "/test/locked")
    assert response.status_code == 409
    assert response.headers["content-type"] == "application/problem+json"
    body = response.json()
    assert body["code"] == "project_locked"
    assert body["type"] == "https://scripts/errors/project_locked"
    assert body["locked_by"] == "Bruno"
    assert body["request_id"] == response.headers["x-request-id"]


async def test_unknown_route_is_not_found(app):
    response = await call(app, "GET", "/v1/nothing-here")
    assert (response.status_code, response.json()["code"]) == (404, "not_found")


async def test_validation_error_names_the_field_never_the_value(app):
    response = await call(app, "GET", f"/test/items/{FILE_NAME}")
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "invalid_request"
    assert body["fields"][0]["loc"] == ["path", "number"]
    assert FILE_NAME not in response.text


async def test_unexpected_error_hides_its_text(app, logs):
    response = await call(app, "GET", "/test/boom")
    assert response.status_code == 500
    body = response.json()
    assert body["code"] == "internal_error"
    assert body["request_id"] == response.headers["x-request-id"]
    assert FILE_NAME not in response.text
    assert FILE_NAME not in json.dumps(logs)
    assert any(line.get("error_type") == "RuntimeError" for line in logs)
    access = [line for line in logs if line["message"] == "request"]
    assert access[-1]["status"] == 500


async def test_request_id_is_kept_when_plain_and_replaced_otherwise(app):
    kept = await call(app, "GET", "/healthz", headers={"X-Request-ID": "abc-123-def"})
    assert kept.headers["x-request-id"] == "abc-123-def"
    replaced = await call(app, "GET", "/healthz", headers={"X-Request-ID": "bad id\nwith newline"})
    assert replaced.headers["x-request-id"] != "bad id\nwith newline"
    assert len(replaced.headers["x-request-id"]) == 32


async def test_access_log_has_the_route_template_never_the_path(app, logs):
    await call(
        app, "GET", f"/test/files/folder/{FILE_NAME}?q={FILE_NAME}", headers={"X-Request-ID": "req-00001"}
    )
    access = [line for line in logs if line["message"] == "request"][-1]
    assert access["route"] == "/test/files/{path:path}"
    assert (access["method"], access["status"], access["request_id"]) == ("GET", 200, "req-00001")
    assert FILE_NAME not in json.dumps(logs)


async def test_unmatched_request_is_logged_without_its_path(app, logs):
    await call(app, "GET", f"/v1/projects/x/{FILE_NAME}")
    access = [line for line in logs if line["message"] == "request"][-1]
    assert access["route"] == "unmatched"
    assert FILE_NAME not in json.dumps(logs)


async def test_openapi_is_under_v1_and_docs_are_not_served(app):
    assert (await call(app, "GET", "/v1/openapi.json")).status_code == 200
    assert (await call(app, "GET", "/docs")).status_code == 404


def test_settings_from_environment(monkeypatch):
    monkeypatch.setenv("CORS_ORIGINS", "https://web.example, http://localhost:3004 ,")
    monkeypatch.setenv("INTEGRATIONS_MODE", "fake")
    settings = Settings(_env_file=None)
    assert settings.cors_origins() == ["https://web.example", "http://localhost:3004"]
    assert settings.INTEGRATIONS_MODE == "fake"


def test_secret_is_read_without_trailing_newline(tmp_path):
    secret = tmp_path / "token"
    secret.write_text("s3cr3t\n")
    assert read_secret(str(secret)) == "s3cr3t"


async def test_each_answer_says_how_long_the_app_took_and_who_may_read_it(monkeypatch):
    monkeypatch.setenv("CORS_ORIGINS", "https://web.example")
    from app.core.config import get_settings

    get_settings.cache_clear()
    try:
        response = await call(create_app(), "GET", "/healthz")
    finally:
        get_settings.cache_clear()
    timing = response.headers["server-timing"]
    assert timing.startswith("app;dur=") and float(timing.split("=")[1]) >= 0
    assert response.headers["timing-allow-origin"] == "https://web.example"
