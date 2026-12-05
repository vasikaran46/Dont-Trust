from __future__ import annotations

import threading
import time
from collections import defaultdict, deque

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from app.config import settings
from app.observability.context import get_request_id

RATE_LIMIT_EXEMPT_PREFIXES = (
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


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Lightweight sliding-window IP rate limiter for public endpoints."""

    def __init__(self, app) -> None:
        super().__init__(app)
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = defaultdict(deque)

    async def dispatch(self, request: Request, call_next) -> Response:
        path = request.url.path
        if any(path == p or path.startswith(p + "/") for p in RATE_LIMIT_EXEMPT_PREFIXES):
            return await call_next(request)

        limit = max(1, settings.rate_limit_rpm)
        client_ip = request.client.host if request.client else "unknown"
        now = time.monotonic()
        cutoff = now - 60.0

        with self._lock:
            q = self._buckets[client_ip]
            while q and q[0] < cutoff:
                q.popleft()
            if len(q) >= limit:
                return JSONResponse(
                    status_code=429,
                    content={
                        "error": "Too many requests",
                        "request_id": get_request_id(),
                    },
                    headers={"Retry-After": "60"},
                )
            q.append(now)

        return await call_next(request)
