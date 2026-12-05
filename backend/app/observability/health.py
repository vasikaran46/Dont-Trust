from __future__ import annotations

import shutil
import threading
import time
from datetime import datetime, timezone
from typing import Any

import psutil

from app.config import runtime_config
from app.db.session import check_db_connectivity
from app.observability.events import record_app_event
from app.observability.metrics import DB_UP, RAZORPAY_UP
from app.services import razorpay_service
from app.services.chaos_state import chaos_state

_state_lock = threading.Lock()
_last_dep_states: dict[str, str] = {}


def _check_config() -> dict[str, Any]:
    started = time.perf_counter()
    required = [
        "DATABASE_URL",
        "RAZORPAY_KEY_ID",
        "RAZORPAY_KEY_SECRET",
        "RAZORPAY_WEBHOOK_SECRET",
        "ADAPTION_API_KEY",
    ]
    missing = [k for k in required if not runtime_config.get_env_value(k)]
    latency_ms = round((time.perf_counter() - started) * 1000, 2)

    if missing:
        return {
            "status": "unhealthy",
            "latency_ms": latency_ms,
            "detail": f"missing required configuration keys: {', '.join(missing)}",
        }

    rzp_id = runtime_config.get_env_value("RAZORPAY_KEY_ID")
    if not rzp_id.startswith("rzp_test_"):
        return {
            "status": "unhealthy",
            "latency_ms": latency_ms,
            "detail": "RAZORPAY_KEY_ID must use test mode prefix rzp_test_",
        }

    adaption_key = runtime_config.get_env_value("ADAPTION_API_KEY")
    if adaption_key and not adaption_key.startswith("pt_live_"):
        return {
            "status": "degraded",
            "latency_ms": latency_ms,
            "detail": "ADAPTION_API_KEY does not match expected pt_live_ prefix",
        }

    return {
        "status": "healthy",
        "latency_ms": latency_ms,
        "detail": "all required configuration keys present",
    }


def _check_llm_api() -> dict[str, Any]:
    started = time.perf_counter()
    if chaos_state.llm_rate_limit:
        return {
            "status": "degraded",
            "latency_ms": round((time.perf_counter() - started) * 1000, 2),
            "detail": "upstream LLM API returning 429 Too Many Requests",
        }
    key = runtime_config.get_env_value("ADAPTION_API_KEY")
    latency_ms = round((time.perf_counter() - started) * 1000, 2)
    if not key:
        return {
            "status": "unhealthy",
            "latency_ms": latency_ms,
            "detail": "ADAPTION_API_KEY missing",
        }
    return {
        "status": "healthy",
        "latency_ms": latency_ms,
        "detail": f"endpoint configured ({runtime_config.base.adaption_model})",
    }


def _check_disk() -> dict[str, Any]:
    started = time.perf_counter()
    if chaos_state.disk_full_simulation:
        return {
            "status": "unhealthy",
            "latency_ms": round((time.perf_counter() - started) * 1000, 2),
            "detail": "disk utilization at 99.4% (ENOSPC risk)",
        }
    usage = shutil.disk_usage(".")
    used_pct = round((usage.used / usage.total) * 100, 2) if usage.total else 0.0
    latency_ms = round((time.perf_counter() - started) * 1000, 2)
    status = "healthy" if used_pct < 90.0 else ("degraded" if used_pct < 97.0 else "unhealthy")
    return {
        "status": status,
        "latency_ms": latency_ms,
        "detail": f"disk usage {used_pct}%",
    }


def _check_memory() -> dict[str, Any]:
    started = time.perf_counter()
    proc = psutil.Process()
    rss_mb = (proc.memory_info().rss + chaos_state.simulated_leaked_bytes) / (1024 * 1024)
    latency_ms = round((time.perf_counter() - started) * 1000, 2)
    if chaos_state.memory_leak and chaos_state.simulated_leaked_bytes >= 100 * 1024 * 1024:
        return {
            "status": "degraded",
            "latency_ms": latency_ms,
            "detail": f"elevated process RSS {rss_mb:.1f} MB",
        }
    if rss_mb > 1536:
        return {
            "status": "degraded",
            "latency_ms": latency_ms,
            "detail": f"process RSS {rss_mb:.1f} MB exceeds soft threshold",
        }
    return {
        "status": "healthy",
        "latency_ms": latency_ms,
        "detail": f"process RSS {rss_mb:.1f} MB",
    }


def _track_dependency_transitions(checks: dict[str, dict[str, Any]]) -> None:
    tracked = ("database", "razorpay", "llm_api")
    with _state_lock:
        for name in tracked:
            new_status = checks[name]["status"]
            prev_status = _last_dep_states.get(name)
            if prev_status is not None and prev_status != new_status:
                record_app_event(
                    event_type="dependency_state_change",
                    detail={
                        "dependency": name,
                        "previous": prev_status,
                        "current": new_status,
                        "reason": checks[name]["detail"],
                    },
                )
            _last_dep_states[name] = new_status


def run_health_checks() -> tuple[dict[str, Any], int]:
    db_ok, db_ms, db_detail = check_db_connectivity()
    DB_UP.set(1 if db_ok else 0)

    rzp_ok, rzp_ms, rzp_detail = razorpay_service.check_razorpay_health()
    RAZORPAY_UP.set(1 if rzp_ok else 0)

    checks = {
        "database": {
            "status": "healthy" if db_ok else "unhealthy",
            "latency_ms": db_ms,
            "detail": db_detail,
        },
        "razorpay": {
            "status": "healthy" if rzp_ok else "degraded",
            "latency_ms": rzp_ms,
            "detail": rzp_detail,
        },
        "llm_api": _check_llm_api(),
        "config": _check_config(),
        "disk": _check_disk(),
        "memory": _check_memory(),
    }

    _track_dependency_transitions(checks)

    statuses = [c["status"] for c in checks.values()]
    if "unhealthy" in statuses:
        overall = "unhealthy"
        http_status = 503
    elif "degraded" in statuses:
        overall = "degraded"
        http_status = 200
    else:
        overall = "healthy"
        http_status = 200

    uptime_seconds = round(
        max(0.0, time.monotonic() - (runtime_config.start_monotonic or time.monotonic())),
        2,
    )

    body = {
        "status": overall,
        "version": runtime_config.app_version,
        "git_sha": runtime_config.git_sha,
        "deployed_at": runtime_config.deployed_at.astimezone(timezone.utc).isoformat(),
        "uptime_seconds": uptime_seconds,
        "checks": checks,
    }
    return body, http_status
