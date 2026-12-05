from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse

from app.config import settings
from app.observability.events import get_recent_timeline, record_app_event
from app.observability.health import run_health_checks
from app.observability.logging import log_ring_buffer
from app.observability.metrics import render_metrics

router = APIRouter(tags=["observability"])
logger = logging.getLogger("dont_trust.alerts")

_received_alerts: list[dict[str, Any]] = []


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    normalized = ts.strip().replace("Z", "+00:00")
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


@router.get("/")
def root_info() -> dict[str, Any]:
    return {
        "service": "dont-trust",
        "version": settings.app_version,
        "status": "running",
        "endpoints": {
            "frontend": "http://localhost:5173",
            "docs": "/docs",
            "health": "/health",
            "metrics": "/metrics",
            "logs": "/logs",
            "recent": "/recent",
            "movies": "/movies",
            "chaos_status": "/chaos/status",
        },
    }


@router.get("/health")
def health() -> JSONResponse:
    body, code = run_health_checks()
    return JSONResponse(status_code=code, content=body)


@router.get("/metrics")
def metrics(authorization: str | None = Header(default=None)) -> Response:
    if settings.require_metrics_auth:
        expected = f"Bearer {settings.metrics_bearer_token}"
        if authorization != expected:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or missing metrics bearer token",
            )
    payload, content_type = render_metrics()
    return Response(content=payload, media_type=content_type)


@router.get("/logs")
def get_logs(
    level: str | None = Query(default=None),
    since: str | None = Query(default=None),
    until: str | None = Query(default=None),
    endpoint: str | None = Query(default=None),
    request_id: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=5000),
) -> dict[str, Any]:
    try:
        since_dt = _parse_iso(since)
        until_dt = _parse_iso(until)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid ISO-8601 timestamp for since/until",
        ) from exc

    entries = log_ring_buffer.query(
        level=level,
        since=since_dt,
        until=until_dt,
        endpoint=endpoint,
        request_id=request_id,
        limit=limit,
    )
    return {"count": len(entries), "logs": entries}


@router.get("/recent")
@router.get("/logs/recent")
def get_recent(limit: int = Query(default=50, ge=1, le=500)) -> dict[str, Any]:
    return get_recent_timeline(limit=limit)


@router.post("/alerts-sink")
async def alerts_sink(request: Request) -> dict[str, Any]:
    """Optional Alertmanager webhook receiver for local Sentinel integration tests."""
    payload = await request.json()
    _received_alerts.append(payload)
    if len(_received_alerts) > 200:
        del _received_alerts[: len(_received_alerts) - 200]
    logger.warning(f"Alertmanager webhook received: status={payload.get('status')}")
    record_app_event(
        event_type="alert_received",
        detail={"status": payload.get("status"), "alerts_count": len(payload.get("alerts", []))},
    )
    return {"accepted": True, "stored_count": len(_received_alerts)}


@router.get("/alerts-sink")
def get_alerts_sink() -> dict[str, Any]:
    return {"count": len(_received_alerts), "alerts": list(reversed(_received_alerts))}
