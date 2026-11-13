"""PERF-1: middleware ASGI de latencia por peticion (ver app/utils/perf.py). Solo mide; no altera estado, cuerpo ni codigo HTTP."""

import json
import logging
import time

from app.utils import perf
from app.utils.error_handling import current_request_id

logger = logging.getLogger("app.perf")

TIMING_ALLOW_ORIGIN = b"timing-allow-origin"


class TimingMiddleware:
    def __init__(self, app, *, enabled=True, server_timing=False, log_operations=False, allowed_origins=()):
        self.app = app
        self.enabled = enabled
        self.server_timing = server_timing
        self.log_operations = log_operations
        self.allowed_origins = {origin.rstrip("/") for origin in allowed_origins}

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not self.enabled:
            await self.app(scope, receive, send)
            return

        timing, token = perf.begin()
        state = {"status": 500, "header_ms": None}
        origin = None

        for key, value in scope.get("headers", []):
            if key == b"origin":
                origin = value.decode("latin-1").rstrip("/")
                break

        async def send_with_timing(message):
            if message["type"] == "http.response.start":
                state["status"] = message["status"]
                state["header_ms"] = (time.perf_counter() - timing.started) * 1000.0

                if self.server_timing:
                    headers = list(message.get("headers", []))
                    headers.append((b"server-timing", perf.server_timing_header(timing.summary(state["header_ms"])).encode()))

                    if origin and origin in self.allowed_origins:
                        headers.append((TIMING_ALLOW_ORIGIN, origin.encode("latin-1")))

                    message = {**message, "headers": headers}

            await send(message)

        try:
            await self.app(scope, receive, send_with_timing)
        finally:
            try:
                self._log(scope, timing, state)
            except Exception:  # medir nunca rompe una peticion
                pass

            perf.end(token)

    def _log(self, scope, timing, state):
        total_ms = (time.perf_counter() - timing.started) * 1000.0
        summary = timing.summary(total_ms)
        route = scope.get("route")
        path_template = getattr(route, "path", None) or "unmatched"

        record = {
            "event": "request_timing",
            "request_id": current_request_id(),
            "method": scope.get("method"),
            "path": path_template,
            "status": state["status"],
            "ttfb_ms": round(state["header_ms"], 1) if state["header_ms"] is not None else None,
            **{k: v for k, v in summary.items() if k not in ("operations", "operations_dropped")},
        }

        if self.log_operations:
            record["operations"] = summary["operations"]

        logger.info(json.dumps(record, separators=(",", ":"), default=str))
