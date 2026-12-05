from __future__ import annotations

import json
import threading
from collections import deque
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import desc, func, select

from app.config import runtime_config
from app.db.models import AppEvent
from app.db.session import get_session_factory, is_wrong_db_url_simulated
from app.observability.context import get_request_id

_lock = threading.RLock()
_recent_requests: deque[dict[str, Any]] = deque(maxlen=500)
_in_memory_events: deque[dict[str, Any]] = deque(maxlen=500)


def record_recent_request(
    *,
    endpoint: str,
    method: str,
    status: int,
    latency_ms: float,
    error: str | None = None,
    request_id: str | None = None,
) -> None:
    with _lock:
        _recent_requests.append(
            {
                "kind": "request",
                "ts": datetime.now(timezone.utc).isoformat(),
                "endpoint": endpoint,
                "method": method,
                "status": status,
                "latency_ms": round(latency_ms, 2),
                "error": error,
                "request_id": request_id or get_request_id() or None,
            }
        )


def record_app_event(
    *,
    event_type: str,
    detail: dict[str, Any],
    version: str | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    """Persist an application lifecycle event in app_events and in-memory fallback."""
    resolved_version = version or runtime_config.app_version
    resolved_rid = request_id or get_request_id() or None
    now = datetime.now(timezone.utc)

    item = {
        "kind": "event",
        "ts": now.isoformat(),
        "event_type": event_type,
        "version": resolved_version,
        "detail": detail,
        "request_id": resolved_rid,
    }
    with _lock:
        _in_memory_events.append(item)

    if not is_wrong_db_url_simulated():
        try:
            factory = get_session_factory()
            with factory() as db:
                row = AppEvent(
                    event_type=event_type,
                    version=resolved_version,
                    detail_json=json.dumps(detail, default=str),
                    request_id=resolved_rid,
                )
                db.add(row)
                db.commit()
        except Exception:
            # Never crash caller if event persistence hits transient DB failure
            pass

    return item


def count_restart_events() -> int:
    if is_wrong_db_url_simulated():
        return 1
    try:
        factory = get_session_factory()
        with factory() as db:
            cnt = db.scalar(select(func.count(AppEvent.id)).where(AppEvent.event_type == "restart"))
            return int(cnt or 0)
    except Exception:
        return 1


def get_recent_timeline(limit: int = 50) -> dict[str, Any]:
    limit = max(1, min(limit, 500))
    with _lock:
        reqs = list(_recent_requests)
        mem_events = list(_in_memory_events)

    db_events: list[dict[str, Any]] = []
    if not is_wrong_db_url_simulated():
        try:
            factory = get_session_factory()
            with factory() as db:
                rows = db.scalars(
                    select(AppEvent).order_by(desc(AppEvent.id)).limit(limit)
                ).all()
                for row in rows:
                    ts = row.created_at
                    if ts.tzinfo is None:
                        ts = ts.replace(tzinfo=timezone.utc)
                    try:
                        detail = json.loads(row.detail_json)
                    except Exception:
                        detail = {"raw": row.detail_json}
                    db_events.append(
                        {
                            "kind": "event",
                            "ts": ts.isoformat(),
                            "event_type": row.event_type,
                            "version": row.version,
                            "detail": detail,
                            "request_id": row.request_id,
                        }
                    )
        except Exception:
            db_events = []

    events = db_events if db_events else mem_events
    combined = reqs + events
    combined.sort(key=lambda x: x["ts"], reverse=True)
    items = combined[:limit]

    return {
        "count": len(items),
        "items": items,
        "requests": list(reversed(reqs))[:limit],
        "events": events[:limit],
    }


def clear_in_memory_recent() -> None:
    with _lock:
        _recent_requests.clear()
        _in_memory_events.clear()
