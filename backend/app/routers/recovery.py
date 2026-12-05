from __future__ import annotations

import hmac
import json
import logging
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Body, Depends, Header, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import desc, select

from app.config import runtime_config, settings
from app.db.models import ConfigHistory
from app.db.session import (
    get_pool_stats,
    get_session_factory,
    set_failed_migration_simulation,
    set_wrong_db_url_simulation,
)
from app.observability.events import record_app_event
from app.observability.metrics import (
    DB_POOL_IN_USE,
    DB_POOL_SIZE,
    DB_UP,
    QUEUE_DEPTH,
    RAZORPAY_UP,
    sync_app_info,
)
from app.routers import admin as admin_router
from app.services import booking_service, chaos_service, razorpay_service
from app.services.chaos_state import chaos_state
from app.services.invariant_service import compute_invariants, reconcile_paid_bookings

router = APIRouter(prefix="/recovery", tags=["recovery"])
logger = logging.getLogger("dont_trust.recovery")


class RecoveryExecuteRequest(BaseModel):
    action: str | None = Field(default=None, description="Recovery action name or 'auto'")
    command: str | None = Field(default=None, description="Alias for action")
    scenario: str | None = Field(default=None, description="Optional target scenario/incident name")
    incident: str | None = Field(default=None, description="Alias for scenario")
    params: dict[str, Any] = Field(default_factory=dict)
    reconcile: bool = True
    reason: str | None = None
    actor: str = "sentinel-agent"


def require_recovery_token(authorization: str | None = Header(default=None)) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Bearer recovery token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = authorization[7:].strip()
    expected = settings.recovery_token
    if not token or not hmac.compare_digest(token, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid recovery token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return token


def _do_reconcile() -> dict[str, Any]:
    factory = get_session_factory()
    with factory() as db:
        return reconcile_paid_bookings(db)


def _do_release_holds() -> dict[str, Any]:
    factory = get_session_factory()
    with factory() as db:
        expired = booking_service.release_expired_holds(db)
        invariants = compute_invariants(db)
    return {"expired_holds_released": expired, "invariants": invariants}


def _do_config_rollback(actor: str) -> dict[str, Any]:
    prev_snapshot = runtime_config.export_safe_snapshot()
    chaos_state.wrong_db_url = False
    set_wrong_db_url_simulation(False)
    DB_UP.set(1)

    factory = get_session_factory()
    with factory() as db:
        baseline = db.scalar(
            select(ConfigHistory)
            .where(ConfigHistory.is_good_baseline.is_(True))
            .order_by(desc(ConfigHistory.id))
            .limit(1)
        )
        if baseline is not None:
            target_snapshot = json.loads(baseline.config_snapshot_safe)
        else:
            runtime_config.reset_to_base()
            target_snapshot = runtime_config.export_safe_snapshot()

        runtime_config.apply_safe_snapshot(target_snapshot)
        runtime_config.razorpay_key_secret = runtime_config.base.razorpay_key_secret
        runtime_config.hidden_env_vars.clear()
        chaos_state.bad_razorpay_secret = False
        chaos_state.missing_env_var = None
        chaos_state.bad_release = runtime_config.bad_release_active
        RAZORPAY_UP.set(1)
        sync_app_info()

        db.add(
            ConfigHistory(
                config_key="recovery_config_rollback",
                config_snapshot_safe=json.dumps(runtime_config.export_safe_snapshot()),
                previous_snapshot_safe=json.dumps(prev_snapshot),
                changed_by=actor,
                is_good_baseline=True,
            )
        )
        db.commit()
        baseline_id = baseline.id if baseline else None

    record_app_event(
        event_type="config_changed",
        detail={
            "keys": ["RAZORPAY_KEY_SECRET", "ADAPTION_API_KEY", "DATABASE_URL", "APP_VERSION"],
            "action": "recovery_config_rollback",
            "actor": actor,
        },
    )
    return {
        "rolled_back": True,
        "restored_from_id": baseline_id,
        "current": runtime_config.export_safe_snapshot(),
    }


def _do_release_rollback(actor: str, target_version: str | None, target_sha: str | None, reconcile: bool) -> dict[str, Any]:
    prev_version = runtime_config.app_version
    resolved_ver = target_version or runtime_config.previous_app_version or settings.app_version
    resolved_sha = target_sha or runtime_config.previous_git_sha or settings.git_sha

    prev_snapshot = runtime_config.export_safe_snapshot()
    runtime_config.app_version = resolved_ver
    runtime_config.git_sha = resolved_sha
    runtime_config.bad_release_active = False
    chaos_state.bad_release = False
    sync_app_info()

    factory = get_session_factory()
    with factory() as db:
        db.add(
            ConfigHistory(
                config_key="recovery_release_rollback",
                config_snapshot_safe=json.dumps(runtime_config.export_safe_snapshot()),
                previous_snapshot_safe=json.dumps(prev_snapshot),
                changed_by=actor,
                is_good_baseline=True,
            )
        )
        db.commit()
        reconcile_summary = reconcile_paid_bookings(db) if reconcile else None

    record_app_event(
        event_type="deploy",
        version=resolved_ver,
        detail={
            "action": "rollback",
            "previous_version": prev_version,
            "new_version": resolved_ver,
            "git_sha": resolved_sha,
            "actor": actor,
        },
    )
    return {
        "rolled_back": True,
        "previous_version": prev_version,
        "version": resolved_ver,
        "git_sha": resolved_sha,
        "reconcile": reconcile_summary,
    }


def _do_fix_double_booking() -> dict[str, Any]:
    chaos_state.double_booking = False
    resolved = chaos_service._restore_active_booking_unique_index()
    factory = get_session_factory()
    with factory() as db:
        invariants = compute_invariants(db)
    return {"resolved_duplicates": resolved, "unique_index_restored": True, "invariants": invariants}


def _do_drain_pool() -> dict[str, Any]:
    with chaos_state._lock:
        closed = 0
        for conn in chaos_state.leaked_connections:
            try:
                conn.close()
                closed += 1
            except Exception:
                pass
        chaos_state.leaked_connections.clear()
        chaos_state.db_pool_exhaustion = False
    in_use, cap = get_pool_stats()
    DB_POOL_IN_USE.set(in_use)
    DB_POOL_SIZE.set(cap)
    return {"closed_leaked_connections": closed, "db_pool_in_use": in_use, "db_pool_size": cap}


def _do_clear_memory() -> dict[str, Any]:
    with chaos_state._lock:
        chaos_state.memory_leak = False
        chunks = len(chaos_state.leak_chunks)
        chaos_state.leak_chunks.clear()
        chaos_state.simulated_leaked_bytes = 0
    return {"cleared_chunks": chunks}


def _recover_scenario(scenario: str, req: RecoveryExecuteRequest, background_tasks: BackgroundTasks) -> dict[str, Any]:
    if scenario == "bad_release":
        return _do_release_rollback(
            req.actor,
            req.params.get("target_version"),
            req.params.get("target_git_sha"),
            req.reconcile,
        )
    if scenario == "paid_but_pending":
        chaos_state.paid_but_pending = False
        return _do_reconcile()
    if scenario == "double_booking":
        return _do_fix_double_booking()
    if scenario == "stale_price_bug":
        chaos_state.stale_price_bug = False
        return {"stale_price_bug_cleared": True}
    if scenario in ("bad_razorpay_secret", "missing_env_var", "wrong_db_url"):
        return _do_config_rollback(req.actor)
    if scenario == "razorpay_timeout":
        chaos_state.razorpay_timeout = False
        runtime_config.razorpay_circuit_breaker_enabled = True
        razorpay_service.circuit_breaker.reset()
        RAZORPAY_UP.set(1)
        return {"razorpay_recovered": True, "circuit_breaker_enabled": True}
    if scenario == "db_pool_exhaustion":
        return _do_drain_pool()
    if scenario == "memory_leak":
        return _do_clear_memory()
    if scenario == "failed_migration":
        chaos_state.failed_migration = False
        set_failed_migration_simulation(False)
        return {"failed_migration_cleared": True}
    if scenario == "unhandled_exception":
        chaos_state.unhandled_exception = False
        chaos_state._unhandled_counter = 0
        return {"unhandled_exception_cleared": True}
    if scenario == "infinite_loop_hang":
        chaos_state.infinite_loop_hang = False
        chaos_state.hang_seconds = 35.0
        return {"infinite_loop_hang_cleared": True}
    if scenario == "llm_rate_limit":
        chaos_state.llm_rate_limit = False
        return {"llm_rate_limit_cleared": True}
    if scenario == "disk_full_simulation":
        chaos_state.disk_full_simulation = False
        return {"disk_full_simulation_cleared": True}
    if scenario == "latency_drift":
        chaos_state.latency_drift = False
        chaos_state.latency_drift_seconds = 0.0
        return {"latency_drift_cleared": True}
    if scenario == "traffic_drop_to_zero":
        chaos_state.traffic_drop_to_zero = False
        return {"traffic_drop_cleared": True}
    if scenario == "login_burst":
        chaos_state.login_burst = False
        return {"login_burst_cleared": True}
    if scenario == "queue_backlog":
        chaos_state.queue_backlog = False
        chaos_state.simulated_queue_depth = 0
        QUEUE_DEPTH.set(0)
        return {"queue_depth": 0}
    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Unsupported scenario '{scenario}'")


@router.post("/execute", dependencies=[Depends(require_recovery_token)])
def execute_recovery(
    background_tasks: BackgroundTasks,
    payload: RecoveryExecuteRequest | None = Body(default=None),
) -> dict[str, Any]:
    req = payload or RecoveryExecuteRequest()
    raw_action = (req.action or req.command or "").strip().lower()
    raw_scenario = (req.scenario or req.incident or "").strip().lower()

    if not raw_action and raw_scenario:
        raw_action = raw_scenario
    if not raw_action:
        raw_action = "auto"

    result: dict[str, Any]
    executed_action = raw_action

    if raw_action in ("reconcile", "reconcile_bookings", "reconcile_paid_bookings"):
        result = _do_reconcile()
    elif raw_action in ("rollback", "deployment_rollback", "rollback_release"):
        result = _do_release_rollback(
            req.actor,
            req.params.get("target_version"),
            req.params.get("target_git_sha"),
            req.reconcile,
        )
    elif raw_action in ("config_rollback", "rollback_config"):
        result = _do_config_rollback(req.actor)
    elif raw_action in ("update_config", "set_config", "toggle_circuit_breaker", "enable_circuit_breaker", "disable_circuit_breaker"):
        prev_snapshot = runtime_config.export_safe_snapshot()
        if raw_action == "enable_circuit_breaker":
            runtime_config.razorpay_circuit_breaker_enabled = True
        elif raw_action == "disable_circuit_breaker":
            runtime_config.razorpay_circuit_breaker_enabled = False
            razorpay_service.circuit_breaker.reset()
        elif "razorpay_circuit_breaker_enabled" in req.params:
            runtime_config.razorpay_circuit_breaker_enabled = bool(req.params["razorpay_circuit_breaker_enabled"])
            if not runtime_config.razorpay_circuit_breaker_enabled:
                razorpay_service.circuit_breaker.reset()
        if "razorpay_timeout_seconds" in req.params:
            runtime_config.razorpay_timeout_seconds = max(0.5, float(req.params["razorpay_timeout_seconds"]))
        sync_app_info()
        factory = get_session_factory()
        with factory() as db:
            db.add(
                ConfigHistory(
                    config_key="recovery_update_config",
                    config_snapshot_safe=json.dumps(runtime_config.export_safe_snapshot()),
                    previous_snapshot_safe=json.dumps(prev_snapshot),
                    changed_by=req.actor,
                    is_good_baseline=bool(req.params.get("mark_good_baseline", False)),
                )
            )
            db.commit()
        result = {"current": runtime_config.export_safe_snapshot()}
    elif raw_action in ("restart", "clean_restart"):
        record_app_event(
            event_type="recovery_executed",
            detail={"action": "restart", "actor": req.actor, "reason": req.reason},
        )
        logger.warning(f"Clean restart initiated via /recovery/execute by {req.actor}")
        background_tasks.add_task(admin_router._schedule_process_restart)
        return {
            "ok": True,
            "action": "restart",
            "restarting": True,
            "exit_code": admin_router.RESTART_EXIT_CODE,
        }
    elif raw_action in ("fix_double_booking", "restore_seat_lock", "deduplicate_bookings"):
        result = _do_fix_double_booking()
    elif raw_action in ("release_expired_holds", "expire_holds"):
        result = _do_release_holds()
    elif raw_action in ("clear_queue", "drain_queue"):
        chaos_state.queue_backlog = False
        chaos_state.simulated_queue_depth = 0
        QUEUE_DEPTH.set(0)
        result = {"queue_depth": 0}
    elif raw_action in ("reset_chaos", "chaos_reset", "clear_chaos", "heal_all", "recover"):
        result = chaos_service.reset_all_chaos()
    elif raw_action in chaos_service.SCENARIO_CATEGORIES:
        result = _recover_scenario(raw_action, req, background_tasks)
    elif raw_action == "auto":
        active = chaos_state.active_scenarios()
        steps: dict[str, Any] = {}
        if active:
            for sc in active:
                steps[sc] = _recover_scenario(sc, req, background_tasks)
        reconcile_res = _do_reconcile()
        steps["reconcile"] = reconcile_res
        result = {"detected_scenarios": active, "steps": steps}
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Unknown recovery action '{raw_action}'. Supported: auto, reconcile, rollback, "
                "config_rollback, update_config, restart, fix_double_booking, release_expired_holds, "
                "clear_queue, reset_chaos, or any scenario name."
            ),
        )

    record_app_event(
        event_type="recovery_executed",
        detail={
            "action": executed_action,
            "scenario": raw_scenario or None,
            "actor": req.actor,
            "reason": req.reason,
        },
    )
    logger.info(f"Recovery action '{executed_action}' executed by {req.actor}")

    return {
        "ok": True,
        "action": executed_action,
        "actor": req.actor,
        "active_scenarios": chaos_state.active_scenarios(),
        "version": runtime_config.app_version,
        "result": result,
    }
