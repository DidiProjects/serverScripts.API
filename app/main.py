from fastapi import FastAPI

app = FastAPI(title="serverScripts.API", version="0.1.0", docs_url=None, redoc_url=None)


@app.get("/healthz", include_in_schema=False)
async def healthz() -> dict[str, str]:
    """The process is up. Dependencies are checked by /readyz (docs/ARQUITETURA.md, section 12)."""
    return {"status": "ok"}
