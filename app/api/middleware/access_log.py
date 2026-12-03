"""One JSON line per request: method, route, status, duration and who asked; and the time the app
took, as a Server-Timing header, so the portal tells the server's share of a slow request from
the network's (the VM's logs are not at hand when a screen is slow).

The route is the template ("/v1/projects/{slug}/files/{path:path}"), never the path itself: a
path can carry a file name, and the platform keeps none in its logs (CLAUDE.md). No query string,
no body. A request that matched no route is logged as "unmatched".
"""

import time

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.logging import get_logger

log = get_logger("app.access")


class AccessLogMiddleware:
    def __init__(self, app: ASGIApp, timing_origins: list[str] | None = None) -> None:
        self.app = app
        # The browser shows a cross-origin Server-Timing only to the origins Timing-Allow-Origin
        # names: the shell's, as for CORS.
        self.timing_allow = ", ".join(timing_origins or []).encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = time.perf_counter()
        status = 500

        async def send_and_watch(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                took = (time.perf_counter() - started) * 1000
                headers = [*message.get("headers", []), (b"server-timing", f"app;dur={took:.1f}".encode())]
                if self.timing_allow:
                    headers.append((b"timing-allow-origin", self.timing_allow))
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_and_watch)
        finally:
            route = scope.get("route")
            principal = scope.get("state", {}).get("principal")
            log.info(
                "request",
                extra={
                    "method": scope["method"],
                    "route": getattr(route, "path", None) or "unmatched",
                    "status": status,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                    "principal": getattr(principal, "log_name", None),
                },
            )
