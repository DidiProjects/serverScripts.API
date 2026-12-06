from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.middleware.access_log import AccessLogMiddleware
from app.api.middleware.request_id import RequestIdMiddleware
from app.api.v1.internal import egress, keys, slurm_hooks
from app.api.v1.routers import (
    admin,
    events,
    files,
    llm,
    me,
    packages,
    projects,
    reservations,
    services,
    sessions,
    uploads,
)
from app.core import errors
from app.core.config import get_settings
from app.core.logging import configure


def create_app() -> FastAPI:
    settings = get_settings()
    configure(settings.LOG_LEVEL)
    app = FastAPI(
        title=settings.APP_NAME,
        version=settings.APP_VERSION,
        docs_url=None,
        redoc_url=None,
        openapi_url="/v1/openapi.json",
    )
    errors.install(app)

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        """The process is up. Dependencies are checked by /readyz (docs/ARQUITETURA.md, section 12)."""
        return {"status": "ok"}

    app.include_router(me.router)
    app.include_router(projects.router)
    app.include_router(projects.invitations)
    app.include_router(sessions.router)
    app.include_router(packages.router)
    app.include_router(files.router)
    app.include_router(uploads.router)
    app.include_router(events.router)
    app.include_router(admin.router)
    app.include_router(reservations.router)
    app.include_router(llm.router)
    app.include_router(services.router)
    app.include_router(slurm_hooks.router)
    app.include_router(keys.router)
    app.include_router(egress.router)

    # Added inner to outer: the request id wraps the access log, which sees the 500 the
    # unexpected-error middleware answers; CORS outermost, so error answers carry its headers too
    # (otherwise the browser hides them from the front as a network error).
    app.add_middleware(errors.UnexpectedErrorMiddleware)
    app.add_middleware(AccessLogMiddleware, timing_origins=settings.cors_origins())
    app.add_middleware(RequestIdMiddleware)
    if settings.cors_origins():
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins(),
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
            allow_headers=[
                "Authorization",
                "Content-Type",
                "X-Request-ID",
                "Tus-Resumable",
                "Upload-Length",
                "Upload-Offset",
                "Upload-Metadata",
            ],
            expose_headers=["X-Request-ID", "Location", "Upload-Offset", "Tus-Resumable"],
        )
    return app


app = create_app()
