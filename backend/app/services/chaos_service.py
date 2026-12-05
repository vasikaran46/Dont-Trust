from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import and_, select, text

from app.config import runtime_config
from app.db.models import Booking
from app.db.session import (
    get_engine,
    get_pool_stats,
    get_session_factory,
    is_wrong_db_url_simulated,
    set_failed_migration_simulation,
    set_wrong_db_url_simulation,
)
from app.observability.events import record_app_event
from app.observability.metrics import (
    DB_POOL_IN_USE,
    DB_POOL_SIZE,
    DB_UP,
    FAILED_LOGINS_TOTAL,
    QUEUE_DEPTH,
    RAZORPAY_UP,
    sync_app_info,
)
from app.services import razorpay_service
from app.services.chaos_state import chaos_state
from app.services.invariant_service import compute_invariants, reconcile_paid_bookings

logger = logging.getLogger("dont_trust.chaos")

SCENARIO_CATEGORIES: dict[str, str] = {
    "unhandled_exception": "runtime_application",
    "infinite_loop_hang": "runtime_application",
    "bad_razorpay_secret": "configuration_environment",
    "missing_env_var": "configuration_environment",
    "wrong_db_url": "configuration_environment",
    "db_pool_exhaustion": "dependency_infrastructure",
    "razorpay_timeout": "dependency_infrastructure",
    "llm_rate_limit": "dependency_infrastructure",
    "disk_full_simulation": "dependency_infrastructure",
    "bad_release": "deployment_release",
    "failed_migration": "deployment_release",
    "double_booking": "data_logic",
    "paid_but_pending": "data_logic",
    "stale_price_bug": "data_logic",
    "memory_leak": "abnormal_behavior",
    "latency_drift": "abnormal_behavior",
    "traffic_drop_to_zero": "abnormal_behavior",
    "login_burst": "abnormal_behavior",
    "queue_backlog": "abnormal_behavior",
}


class UnknownChaosScenarioError(Exception):
    pass


def _drop_active_booking_unique_index() -> None:
    engine = get_engine()
    with engine.begin() as conn:
        conn.execute(text("DROP INDEX IF EXISTS uq_active_booking_show_seat"))


def _restore_active_booking_unique_index() -> int:
    """Resolve duplicate active seat bookings if present and recreate unique partial index."""
    factory = get_session_factory()
    resolved_dups = 0
    with factory() as db:
        active = db.scalars(
            select(Booking)
            .where(Booking.status.in_(("HELD", "PENDING", "CONFIRMED")))
            .order_by(Booking.created_at)
        ).all()
        seen: set[tuple[int, int]] = set()
        for b in active:
            key = (b.show_id, b.seat_id)
            if key in seen:
                b.status = "FAILED"
                resolved_dups += 1
            else:
                seen.add(key)
        if resolved_dups:
            db.commit()

    engine = get_engine()
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_active_booking_show_seat "
                "ON bookings (show_id, seat_id) "
                "WHERE status IN ('HELD', 'PENDING', 'CONFIRMED')"
            )
        )
    return resolved_dups


def inject_scenario(scenario: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    if scenario not in SCENARIO_CATEGORIES:
        raise UnknownChaosScenarioError(f"Unknown scenario '{scenario}'")

    params = params or {}
    category = SCENARIO_CATEGORIES[scenario]

    with chaos_state._lock:
        if scenario == "unhandled_exception":
            chaos_state.unhandled_exception = True
            chaos_state._unhandled_counter = 0

        elif scenario == "infinite_loop_hang":
            chaos_state.infinite_loop_hang = True
            if "hang_seconds" in params:
                chaos_state.hang_seconds = float(params["hang_seconds"])

        elif scenario == "bad_razorpay_secret":
            chaos_state.bad_razorpay_secret = True
            runtime_config.razorpay_key_secret = "corrupted_invalid_secret_val"
            record_app_event(
                event_type="config_changed",
                detail={"keys": ["RAZORPAY_KEY_SECRET"], "action": "updated"},
            )

        elif scenario == "missing_env_var":
            target_key = str(params.get("key") or "ADAPTION_API_KEY")
            chaos_state.missing_env_var = target_key
            runtime_config.hidden_env_vars.add(target_key)
            record_app_event(
                event_type="config_changed",
                detail={"keys": [target_key], "action": "removed"},
            )

        elif scenario == "wrong_db_url":
            chaos_state.wrong_db_url = True
            set_wrong_db_url_simulation(True)
            DB_UP.set(0)
            record_app_event(
                event_type="config_changed",
                detail={"keys": ["DATABASE_URL"], "action": "updated"},
            )
            logging.getLogger("dont_trust.db").error(
                'FATAL: password authentication failed for user "postgres"'
            )

        elif scenario == "db_pool_exhaustion":
            chaos_state.db_pool_exhaustion = True
            engine = get_engine()
            _, capacity = get_pool_stats()
            # Checkout and leak all available connections until pool saturates
            for _ in range(capacity):
                try:
                    conn = engine.connect()
                    chaos_state.leaked_connections.append(conn)
                except Exception:
                    break
            in_use, cap = get_pool_stats()
            DB_POOL_IN_USE.set(in_use)
            DB_POOL_SIZE.set(cap)
            logging.getLogger("dont_trust.db").error(
                f"Connection pool saturation detected ({in_use}/{cap} connections checked out)"
            )

        elif scenario == "razorpay_timeout":
            chaos_state.razorpay_timeout = True
            RAZORPAY_UP.set(0)
            logging.getLogger("dont_trust.razorpay").error(
                "Razorpay upstream health probe timed out after 5000ms"
            )

        elif scenario == "llm_rate_limit":
            chaos_state.llm_rate_limit = True
            logging.getLogger("dont_trust.agent").warning(
                "Adaption LLM API returned 429 Too Many Requests; quota window saturated"
            )

        elif scenario == "disk_full_simulation":
            chaos_state.disk_full_simulation = True
            logging.getLogger("dont_trust.system").error(
                "OSError: [Errno 28] No space left on device (/var/lib/dont-trust)"
            )

        elif scenario == "bad_release":
            chaos_state.bad_release = True
            runtime_config.previous_app_version = runtime_config.app_version
            runtime_config.previous_git_sha = runtime_config.git_sha
            runtime_config.app_version = str(params.get("version") or "1.1.0-bad")
            runtime_config.git_sha = str(params.get("git_sha") or "bad9999")
            runtime_config.bad_release_active = True
            sync_app_info()
            record_app_event(
                event_type="deploy",
                version=runtime_config.app_version,
                detail={
                    "previous_version": runtime_config.previous_app_version,
                    "new_version": runtime_config.app_version,
                    "git_sha": runtime_config.git_sha,
                },
            )

        elif scenario == "failed_migration":
            chaos_state.failed_migration = True
            set_failed_migration_simulation(True)
            logging.getLogger("dont_trust.db").error(
                'Schema mismatch detected: column "promo_discount_paise" of relation "bookings" does not exist'
            )

        elif scenario == "double_booking":
            chaos_state.double_booking = True
            _drop_active_booking_unique_index()

        elif scenario == "paid_but_pending":
            chaos_state.paid_but_pending = True

        elif scenario == "stale_price_bug":
            chaos_state.stale_price_bug = True

        elif scenario == "memory_leak":
            chaos_state.memory_leak = True
            # Allocate a modest 8MB buffer + track simulated RSS growth cleanly for alerts/health
            chaos_state.leak_chunks.append(bytearray(8 * 1024 * 1024))
            chaos_state.simulated_leaked_bytes += 128 * 1024 * 1024
            logging.getLogger("dont_trust.system").warning(
                "Process RSS memory growth accelerating across recent intervals"
            )

        elif scenario == "latency_drift":
            chaos_state.latency_drift = True
            chaos_state.latency_drift_seconds = float(params.get("initial_delay", 1.15))

        elif scenario == "traffic_drop_to_zero":
            chaos_state.traffic_drop_to_zero = True

        elif scenario == "login_burst":
            chaos_state.login_burst = True
            burst_count = int(params.get("count", 25))
            source_ip = str(params.get("ip") or "203.0.113.42")
            FAILED_LOGINS_TOTAL.inc(burst_count)
            logging.getLogger("dont_trust.auth").warning(
                f"Repeated failed login attempts ({burst_count}) from IP {source_ip}"
            )

        elif scenario == "queue_backlog":
            chaos_state.queue_backlog = True
            chaos_state.simulated_queue_depth = max(
                chaos_state.simulated_queue_depth + 35, 35
            )
            QUEUE_DEPTH.set(chaos_state.simulated_queue_depth)
            logging.getLogger("dont_trust.worker").warning(
                f"Ticket fulfillment queue depth grew to {chaos_state.simulated_queue_depth}"
            )

    record_app_event(
        event_type="chaos_injected",
        detail={"scenario": scenario, "category": category, "params": params},
    )

    return {
        "injected": scenario,
        "category": category,
        "active_scenarios": chaos_state.active_scenarios(),
    }


def reset_all_chaos() -> dict[str, Any]:
    previously_active = chaos_state.active_scenarios()
    resolved_dups = 0
    reconciled_count = 0

    with chaos_state._lock:
        # 1. Release leaked DB pool connections first so DB access works immediately
        for conn in chaos_state.leaked_connections:
            try:
                conn.close()
            except Exception:
                pass
        chaos_state.leaked_connections.clear()
        chaos_state.db_pool_exhaustion = False

        # 2. Clear wrong_db_url & failed_migration
        was_wrong_db = is_wrong_db_url_simulated()
        chaos_state.wrong_db_url = False
        set_wrong_db_url_simulation(False)
        if was_wrong_db:
            DB_UP.set(1)

        chaos_state.failed_migration = False
        set_failed_migration_simulation(False)

        # 3. Clear runtime / hang / env / razorpay / llm / disk
        chaos_state.unhandled_exception = False
        chaos_state._unhandled_counter = 0
        chaos_state.infinite_loop_hang = False
        chaos_state.hang_seconds = 35.0
        chaos_state.bad_razorpay_secret = False
        chaos_state.missing_env_var = None
        chaos_state.razorpay_timeout = False
        RAZORPAY_UP.set(1)
        razorpay_service.circuit_breaker.reset()
        chaos_state.llm_rate_limit = False
        chaos_state.disk_full_simulation = False

        # 4. Roll back bad_release if active
        was_bad_release = chaos_state.bad_release or runtime_config.bad_release_active
        chaos_state.bad_release = False
        runtime_config.reset_to_base()
        sync_app_info()
        if was_bad_release:
            record_app_event(
                event_type="deploy",
                version=runtime_config.app_version,
                detail={
                    "action": "rollback",
                    "version": runtime_config.app_version,
                    "git_sha": runtime_config.git_sha,
                },
            )

        # 5. Clear data/logic & restore unique seat constraint
        was_double = chaos_state.double_booking
        was_paid_pending = chaos_state.paid_but_pending or was_bad_release
        chaos_state.double_booking = False
        chaos_state.paid_but_pending = False
        chaos_state.stale_price_bug = False

        # 6. Clear abnormal behavior state
        chaos_state.memory_leak = False
        chaos_state.leak_chunks.clear()
        chaos_state.simulated_leaked_bytes = 0
        chaos_state.latency_drift = False
        chaos_state.latency_drift_seconds = 0.0
        chaos_state.traffic_drop_to_zero = False
        chaos_state.login_burst = False
        chaos_state.queue_backlog = False
        chaos_state.simulated_queue_depth = 0
        QUEUE_DEPTH.set(0)

    if was_double:
        resolved_dups = _restore_active_booking_unique_index()

    factory = get_session_factory()
    if was_paid_pending:
        with factory() as db:
            res = reconcile_paid_bookings(db)
            reconciled_count = res["reconciled_confirmed_count"]
    else:
        with factory() as db:
            compute_invariants(db)

    in_use, cap = get_pool_stats()
    DB_POOL_IN_USE.set(in_use)
    DB_POOL_SIZE.set(cap)
    DB_UP.set(1)

    record_app_event(
        event_type="chaos_reset",
        detail={
            "cleared_scenarios": previously_active,
            "resolved_duplicates": resolved_dups,
            "reconciled_bookings": reconciled_count,
        },
    )

    return {
        "reset": True,
        "cleared_scenarios": previously_active,
        "active_scenarios": chaos_state.active_scenarios(),
        "resolved_duplicates": resolved_dups,
        "reconciled_bookings": reconciled_count,
    }


def get_chaos_status() -> dict[str, Any]:
    return {
        "chaos_enabled": runtime_config.base.chaos_enabled,
        "active_scenarios": chaos_state.active_scenarios(),
        "available_scenarios": list(SCENARIO_CATEGORIES.keys()),
        "categories": SCENARIO_CATEGORIES,
        "version": runtime_config.app_version,
        "bad_release_active": runtime_config.bad_release_active,
    }
