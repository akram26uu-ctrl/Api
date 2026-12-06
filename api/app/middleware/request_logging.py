from __future__ import annotations

import logging
import time

from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger("ordium.access")


class RequestLoggingMiddleware:
    """Structured access logging without authorization headers or request bodies."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        started = time.perf_counter()
        status_code = 500
        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            duration_ms = (time.perf_counter() - started) * 1000
            request_id = scope.get("state", {}).get("request_id")
            safe_path = scope.get("path", "")
            # Ayor authenticates Pub/Sub pushes with a URL path token. Never write
            # that credential to application access logs.
            path_parts = safe_path.split("/")
            if len(path_parts) >= 8 and path_parts[-4] == "webhooks" and path_parts[-3] == "ayor":
                path_parts[-1] = "{token}"
                safe_path = "/".join(path_parts)
            logger.info(
                "request completed request_id=%s method=%s path=%s status=%s duration_ms=%.2f",
                request_id,
                scope.get("method", ""),
                safe_path,
                status_code,
                duration_ms,
            )
