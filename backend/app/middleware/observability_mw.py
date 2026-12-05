from __future__ import annotations

import asyncio
import logging
import time

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from app.observability.context import clear_request_context, endpoint_var, ensure_request_id, method_var
from app.observability.events import record_recent_request
from app.observability.metrics import (
    APP_ERRORS_TOTAL,
    HTTP_REQUEST_DURATION_SECONDS,
    HTTP_REQUESTS_TOTAL,
)
from app.services.chaos_state import chaos_state

logger = logging.getLogger("dont_trust.http")

EXEMPT_PREFIXES = (
    "/health",
    "/metrics",
    "/logs",
    "/recent",
    "/chaos",
    "/admin",
    "/recovery",
    "/alerts-sink",
    "/docs",
    "/openapi.json",
)


def _is_exempt(path: str) -> bool:
    return any(path == p or path.startswith(p + "/") for p in EXEMPT_PREFIXES)


def _matched_endpoint(request: Request) -> str:
    route = request.scope.get("route")
    if route is not None and getattr(route, "path", None):
        return str(route.path)
    return request.url.path


class ObservabilityMiddleware(BaseHTTPMiddleware):
    """Propagates request_id, records Prometheus metrics, /recent timeline, and structured logs."""

    async def dispatch(self, request: Request, call_next) -> Response:
        rid = ensure_request_id(request.headers.get("X-Request-ID"))
        path = request.url.path
        method = request.method
        exempt = _is_exempt(path)

        endpoint_var.set(path)
        method_var.set(method)

        # traffic_drop_to_zero drops business requests BEFORE incrementing business request counters
        if not exempt and chaos_state.traffic_drop_to_zero:
            clear_request_context()
            return JSONResponse(
                status_code=503,
                content={"error": "Service temporarily unavailable", "request_id": rid},
                headers={"X-Request-ID": rid},
            )

        # latency_drift gradually increases response time on business routes
        if not exempt and chaos_state.latency_drift:
            with chaos_state._lock:
                chaos_state.latency_drift_seconds = min(5.0, chaos_state.latency_drift_seconds + 0.15)
                delay = chaos_state.latency_drift_seconds
            if delay > 0:
                await asyncio.sleep(delay)

        start = time.perf_counter()
        status_code = 500
        error_text: str | None = None

        try:
            response = await call_next(request)
            status_code = response.status_code
            response.headers["X-Request-ID"] = rid
        except Exception as exc:
            elapsed = time.perf_counter() - start
            ep = _matched_endpoint(request)
            endpoint_var.set(ep)
            error_type = type(exc).__name__
            APP_ERRORS_TOTAL.labels(endpoint=ep, error_type=error_type).inc()
            HTTP_REQUESTS_TOTAL.labels(method=method, endpoint=ep, status="500").inc()
            HTTP_REQUEST_DURATION_SECONDS.labels(endpoint=ep).observe(elapsed)
            record_recent_request(
                endpoint=ep,
                method=method,
                status=500,
                latency_ms=elapsed * 1000,
                error=error_type,
                request_id=rid,
            )
            logger.exception(
                f"{method} {ep} failed with {error_type}: {exc}",
                extra={"endpoint": ep, "method": method, "status": 500, "duration_ms": round(elapsed * 1000, 2)},
            )
            clear_request_context()
            return JSONResponse(
                status_code=500,
                content={"error": "Internal server error", "error_type": error_type, "request_id": rid},
                headers={"X-Request-ID": rid},
            )

        elapsed = time.perf_counter() - start
        ep = _matched_endpoint(request)
        endpoint_var.set(ep)
        duration_ms = round(elapsed * 1000, 2)

        HTTP_REQUESTS_TOTAL.labels(method=method, endpoint=ep, status=str(status_code)).inc()
        HTTP_REQUEST_DURATION_SECONDS.labels(endpoint=ep).observe(elapsed)
        if status_code >= 500:
            APP_ERRORS_TOTAL.labels(endpoint=ep, error_type=f"HTTP_{status_code}").inc()
            error_text = f"HTTP {status_code}"

        if ep != "/metrics":
            record_recent_request(
                endpoint=ep,
                method=method,
                status=status_code,
                latency_ms=duration_ms,
                error=error_text,
                request_id=rid,
            )
            log_level = logging.ERROR if status_code >= 500 else (logging.WARNING if status_code >= 400 else logging.INFO)
            logger.log(
                log_level,
                f"{method} {ep} -> {status_code} ({duration_ms}ms)",
                extra={
                    "endpoint": ep,
                    "method": method,
                    "status": status_code,
                    "duration_ms": duration_ms,
                    "error": error_text,
                },
            )

        clear_request_context()
        return response
