"""Admin routes return metadata only: no field of a /v1/admin/* response may be about a file's
name, path or content (CLAUDE.md). Checked on the OpenAPI the app publishes, so every admin route
added later is covered without listing it here."""

import re

from fastapi import FastAPI
from pydantic import BaseModel

from app.main import create_app

FORBIDDEN = re.compile(r"(^|_)(path|paths|file|files|filename|file_name|folder|content|contents)($|_)", re.I)


def offending_fields(app: FastAPI) -> list[str]:
    spec = app.openapi()
    schemas = spec.get("components", {}).get("schemas", {})
    found: list[str] = []

    def walk(schema: dict, where: str, seen: set[str]) -> None:
        if "$ref" in schema:
            name = schema["$ref"].rsplit("/", 1)[-1]
            if name not in seen:
                walk(schemas.get(name, {}), f"{where}->{name}", seen | {name})
            return
        for key, sub in (schema.get("properties") or {}).items():
            if FORBIDDEN.search(key):
                found.append(f"{where}.{key}")
            walk(sub, f"{where}.{key}", seen)
        for combinator in ("items", "additionalProperties"):
            if isinstance(schema.get(combinator), dict):
                walk(schema[combinator], where, seen)
        for combinator in ("anyOf", "oneOf", "allOf"):
            for sub in schema.get(combinator) or []:
                walk(sub, where, seen)

    for path, methods in spec.get("paths", {}).items():
        if not path.startswith("/v1/admin"):
            continue
        for method, operation in methods.items():
            for status, response in (operation.get("responses") or {}).items():
                for media in (response.get("content") or {}).values():
                    walk(media.get("schema", {}), f"{method.upper()} {path} {status}", set())
    return found


def test_admin_responses_carry_no_file_fields():
    assert offending_fields(create_app()) == []


def test_the_check_catches_a_file_field():
    class Item(BaseModel):
        name: str
        file_path: str

    class Listing(BaseModel):
        items: list[Item]

    app = create_app()

    @app.get("/v1/admin/test-listing")
    async def listing() -> Listing:
        return Listing(items=[])

    assert offending_fields(app) == ["GET /v1/admin/test-listing 200->Listing.items->Item.file_path"]
