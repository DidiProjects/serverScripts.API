"""Domain errors and their application/problem+json form (RFC 9457; docs/API.md, section 7).

Every error answer carries a stable `code` the front translates. Nothing of the request goes into
it unless the error itself puts it there: an unexpected failure answers `internal_error` and the
request id, never the exception's text (which can hold a path).
"""

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.logging import get_logger, request_id_var

PROBLEM = "application/problem+json"
TYPE_BASE = "https://scripts/errors/"

log = get_logger(__name__)


class AppError(Exception):
    """An error the API answers on purpose: a code, its status and a message for the person."""

    code = "internal_error"
    status = 500
    title = "Erro interno"

    def __init__(self, detail: str | None = None, **extra: Any) -> None:
        super().__init__(detail or self.title)
        self.detail = detail
        self.extra = extra


class NotFound(AppError):
    code, status, title = "not_found", 404, "Não encontrado"


class Forbidden(AppError):
    code, status, title = "forbidden", 403, "Sem permissão"


class Unauthorized(AppError):
    code, status, title = "unauthorized", 401, "Sem autenticação"


class InvalidRequest(AppError):
    code, status, title = "invalid_request", 422, "Pedido inválido"


class ProjectLocked(AppError):
    code, status, title = "project_locked", 409, "Projeto em uso"


class ProjectInUse(AppError):
    code, status, title = "project_in_use", 409, "Projeto em uso por outra pessoa"


class SlotTaken(AppError):
    code, status, title = "slot_taken", 409, "Período ocupado"


class CannotExtend(AppError):
    code, status, title = "cannot_extend", 409, "Não é possível estender"


class ReservationConflict(AppError):
    code, status, title = "reservation_conflict", 409, "Reserva em conflito"


class LimitExceeded(AppError):
    code, status, title = "limit_exceeded", 422, "Fora dos limites"


class WeeklyHoursExceeded(AppError):
    code, status, title = "weekly_hours_exceeded", 422, "Horas da semana esgotadas"


class TooManySessions(AppError):
    code, status, title = "too_many_sessions", 422, "Sessões demais ao mesmo tempo"


class QuotaExceeded(AppError):
    code, status, title = "quota_exceeded", 413, "Cota excedida"


class ProjectPreparing(AppError):
    code, status, title = "project_preparing", 409, "Projeto em preparo"


class ProjectLimitReached(AppError):
    code, status, title = "project_limit", 422, "Limite de projetos"


class InvitationInvalid(AppError):
    code, status, title = "invitation_invalid", 404, "Convite inválido"


class InvitationOtherEmail(AppError):
    code, status, title = "invitation_other_email", 403, "Convite para outro e-mail"


class InternetNotAllowed(AppError):
    code, status, title = "internet_not_allowed", 422, "Internet não liberada para o projeto"


class InvalidPath(AppError):
    code, status, title = "invalid_path", 422, "Nome ou caminho inválido"


class RepoUnreachable(AppError):
    code, status, title = "repo_unreachable", 422, "Repositório fora do alcance da plataforma"


class ServiceQuotaExceeded(QuotaExceeded):
    """A service's reservation past its weekly hours (API.md section 5)."""

    status = 422


class ServerPaused(AppError):
    code, status, title = "server_paused", 503, "Servidor pausado"


def problem(code: str, status: int, title: str, detail: str | None = None, **extra: Any) -> JSONResponse:
    body: dict[str, Any] = {"type": TYPE_BASE + code, "title": title, "status": status, "code": code}
    if detail:
        body["detail"] = detail
    body.update(extra)
    body["request_id"] = request_id_var.get()
    return JSONResponse(body, status_code=status, media_type=PROBLEM)


_HTTP_CODES = {
    401: ("unauthorized", "Sem autenticação"),
    403: ("forbidden", "Sem permissão"),
    404: ("not_found", "Não encontrado"),
    405: ("method_not_allowed", "Método não permitido"),
    413: ("payload_too_large", "Pedido grande demais"),
}


async def _app_error(_: Request, error: AppError) -> JSONResponse:
    return problem(error.code, error.status, error.title, error.detail, **error.extra)


async def _http_error(_: Request, error: StarletteHTTPException) -> JSONResponse:
    code, title = _HTTP_CODES.get(error.status_code, ("http_error", "Erro"))
    response = problem(code, error.status_code, title)
    for key, value in (error.headers or {}).items():
        response.headers[key] = value
    return response


async def _validation_error(_: Request, error: RequestValidationError) -> JSONResponse:
    # Where each problem is and what kind, never the value sent (it may be a file name).
    fields = [
        {"loc": [str(part) for part in item.get("loc", ())], "type": item.get("type")}
        for item in error.errors()
    ]
    return problem("invalid_request", 422, "Pedido inválido", fields=fields)


class UnexpectedErrorMiddleware:
    """Answers an unexpected exception with internal_error and the request id, logging its type
    only. Starlette runs a handler for Exception outside every middleware, where the request id
    is already gone; this sits inside them."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def watch(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, watch)
        except Exception as error:
            log.error("unexpected error", extra={"error_type": type(error).__name__})
            if started:
                raise
            await problem("internal_error", 500, "Erro interno")(scope, receive, send)


def install(app: FastAPI) -> None:
    app.add_exception_handler(AppError, _app_error)
    app.add_exception_handler(StarletteHTTPException, _http_error)
    app.add_exception_handler(RequestValidationError, _validation_error)


class ServiceNotReady(AppError):
    code, status, title = "service_not_ready", 409, "Sessão de serviço não está pronta"


class ServiceUnreachable(AppError):
    code, status, title = "service_unreachable", 502, "O serviço não respondeu"


class PlatformUnavailable(AppError):
    code, status, title = "platform_unavailable", 503, "Plataforma indisponível"
