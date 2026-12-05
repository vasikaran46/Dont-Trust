from __future__ import annotations

import json
import logging
import os
import threading
import time
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Body, Depends, Header, HTTPException, status
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.config import runtime_config, settings
from app.db.models import ConfigHistory
from app.db.session import get_db, set_wrong_db_url_simulation
from app.observability.events import record_app_event
from app.observability.metrics import DB_UP, RAZORPAY_UP, sync_app_info
from app.schemas.admin import AdminConfigUpdate, AdminReconcileRequest, AdminRollbackRequest
from app.services import razorpay_service
from app.services.chaos_state import chaos_state
from app.services.invariant_service import reconcile_paid_bookings

router = APIRouter(prefix="/admin", tags=["admin"])
logger = logging.getLogger("dont_trust.admin")

RESTART_EXIT_CODE = 42


def require_admin_key(
    x_admin_key: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
) -> str:
    expected = settings.admin_api_key
    bearer_val = ""
    if authorization and authorization.lower().startswith("bearer "):
        bearer_val = authorization[7:].strip()
    if x_admin_key == expected or (bearer_val and bearer_val == expected):
        return "admin"
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or missing admin credentials",
    )


def _perform_process_exit(code: int = RESTART_EXIT_CODE) -> None:
    time.sleep(0.15)
    os._exit(code)


def _schedule_process_restart() -> None:
    t = threading.Thread(target=_perform_process_exit, args=(RESTART_EXIT_CODE,), daemon=True)
    t.start()


@router.post("/reconcile", dependencies=[Depends(require_admin_key)])
def admin_reconcile(
    payload: AdminReconcileRequest | None = Body(default=None),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    actor = payload.changed_by if payload else "sentinel"
    result = reconcile_paid_bookings(db)
    record_app_event(
        event_type="reconcile",
        detail={
            "actor": actor,
            "reconciled_confirmed_count": result["reconciled_confirmed_count"],
            "expired_holds_released_count": result["expired_holds_released_count"],
        },
    )
    logger.info(
        f"Reconciliation completed by {actor}: confirmed={result['reconciled_confirmed_count']}"
    )
    return result


@router.post("/rollback", dependencies=[Depends(require_admin_key)])
def admin_rollback(
    payload: AdminRollbackRequest | None = Body(default=None),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    req = payload or AdminRollbackRequest()
    prev_version = runtime_config.app_version
    target_version = req.target_version or runtime_config.previous_app_version or settings.app_version
    target_sha = req.target_git_sha or runtime_config.previous_git_sha or settings.git_sha

    previous_snapshot = runtime_config.export_safe_snapshot()
    runtime_config.app_version = target_version
    runtime_config.git_sha = target_sha
    runtime_config.bad_release_active = False
    chaos_state.bad_release = False
    sync_app_info()

    new_snapshot = runtime_config.export_safe_snapshot()
    db.add(
        ConfigHistory(
            config_key="release_rollback",
            config_snapshot_safe=json.dumps(new_snapshot),
            previous_snapshot_safe=json.dumps(previous_snapshot),
            changed_by=req.changed_by,
            is_good_baseline=True,
        )
    )
    db.commit()

    record_app_event(
        event_type="deploy",
        version=target_version,
        detail={
            "action": "rollback",
            "previous_version": prev_version,
            "new_version": target_version,
            "git_sha": target_sha,
            "actor": req.changed_by,
        },
    )

    reconcile_summary = None
    if req.reconcile:
        reconcile_summary = reconcile_paid_bookings(db)

    logger.info(f"Rolled back release from {prev_version} to {target_version} ({target_sha})")
    return {
        "rolled_back": True,
        "previous_version": prev_version,
        "version": target_version,
        "git_sha": target_sha,
        "bad_release_active": runtime_config.bad_release_active,
        "reconcile": reconcile_summary,
    }


@router.get("/config", dependencies=[Depends(require_admin_key)])
def get_admin_config(db: Session = Depends(get_db)) -> dict[str, Any]:
    rows = db.scalars(select(ConfigHistory).order_by(desc(ConfigHistory.id)).limit(20)).all()
    history = []
    for r in rows:
        history.append(
            {
                "id": r.id,
                "config_key": r.config_key,
                "config_snapshot": json.loads(r.config_snapshot_safe),
                "changed_by": r.changed_by,
                "is_good_baseline": r.is_good_baseline,
                "created_at": r.created_at.isoformat(),
            }
        )
    return {
        "current": runtime_config.export_safe_snapshot(),
        "circuit_breaker": razorpay_service.circuit_breaker.status_dict(),
        "history": history,
    }


@router.post("/config", dependencies=[Depends(require_admin_key)])
def update_admin_config(
    payload: AdminConfigUpdate,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    prev_snapshot = runtime_config.export_safe_snapshot()
    changed_keys: list[str] = []

    if payload.razorpay_circuit_breaker_enabled is not None:
        runtime_config.razorpay_circuit_breaker_enabled = payload.razorpay_circuit_breaker_enabled
        if not payload.razorpay_circuit_breaker_enabled:
            razorpay_service.circuit_breaker.reset()
        changed_keys.append("RAZORPAY_CIRCUIT_BREAKER_ENABLED")

    if payload.razorpay_timeout_seconds is not None:
        runtime_config.razorpay_timeout_seconds = max(0.5, float(payload.razorpay_timeout_seconds))
        changed_keys.append("RAZORPAY_TIMEOUT_SECONDS")

    if payload.app_version is not None:
        runtime_config.previous_app_version = runtime_config.app_version
        runtime_config.app_version = payload.app_version
        changed_keys.append("APP_VERSION")

    if payload.git_sha is not None:
        runtime_config.previous_git_sha = runtime_config.git_sha
        runtime_config.git_sha = payload.git_sha
        changed_keys.append("GIT_SHA")

    if payload.bad_release_active is not None:
        runtime_config.bad_release_active = payload.bad_release_active
        chaos_state.bad_release = payload.bad_release_active
        changed_keys.append("BAD_RELEASE_ACTIVE")

    sync_app_info()
    new_snapshot = runtime_config.export_safe_snapshot()
    db.add(
        ConfigHistory(
            config_key=",".join(changed_keys) or "runtime_config",
            config_snapshot_safe=json.dumps(new_snapshot),
            previous_snapshot_safe=json.dumps(prev_snapshot),
            changed_by=payload.changed_by,
            is_good_baseline=payload.mark_good_baseline,
        )
    )
    db.commit()

    if changed_keys:
        record_app_event(
            event_type="config_changed",
            detail={"keys": changed_keys, "action": "updated", "actor": payload.changed_by},
        )

    return {"updated_keys": changed_keys, "current": new_snapshot}


@router.post("/config/rollback", dependencies=[Depends(require_admin_key)])
def rollback_admin_config() -> dict[str, Any]:
    prev_snapshot = runtime_config.export_safe_snapshot()

    # Clear DB auth fault first so config_history table is readable for baseline lookup
    chaos_state.wrong_db_url = False
    set_wrong_db_url_simulation(False)
    DB_UP.set(1)

    from app.db.session import get_session_factory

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
                config_key="config_rollback",
                config_snapshot_safe=json.dumps(runtime_config.export_safe_snapshot()),
                previous_snapshot_safe=json.dumps(prev_snapshot),
                changed_by="sentinel",
                is_good_baseline=True,
            )
        )
        db.commit()
        baseline_id = baseline.id if baseline else None

    record_app_event(
        event_type="config_changed",
        detail={
            "keys": ["RAZORPAY_KEY_SECRET", "ADAPTION_API_KEY", "DATABASE_URL", "APP_VERSION"],
            "action": "rollback_to_last_known_good",
        },
    )

    return {
        "rolled_back": True,
        "restored_from_id": baseline_id,
        "current": runtime_config.export_safe_snapshot(),
    }


@router.post("/restart", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_admin_key)])
def admin_restart(background_tasks: BackgroundTasks) -> dict[str, Any]:
    record_app_event(
        event_type="restart",
        detail={"reason": "admin_restart_requested", "version": runtime_config.app_version},
    )
    logger.warning("Clean process restart requested via /admin/restart")
    background_tasks.add_task(_schedule_process_restart)
    return {
        "restarting": True,
        "exit_code": RESTART_EXIT_CODE,
        "message": "Clean process restart scheduled",
    }
