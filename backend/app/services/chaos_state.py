from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ChaosState:
    """In-process state holder for failure scenarios. Cleared on reset or clean restart."""

    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    # 1. Runtime / Application
    unhandled_exception: bool = False
    _unhandled_counter: int = 0
    infinite_loop_hang: bool = False
    hang_seconds: float = 35.0

    # 2. Configuration / Environment
    bad_razorpay_secret: bool = False
    missing_env_var: str | None = None
    wrong_db_url: bool = False

    # 3. Dependency / Infrastructure
    db_pool_exhaustion: bool = False
    leaked_connections: list[Any] = field(default_factory=list)
    razorpay_timeout: bool = False
    llm_rate_limit: bool = False
    disk_full_simulation: bool = False

    # 4. Deployment / Release
    bad_release: bool = False
    failed_migration: bool = False

    # 5. Data / Logic
    double_booking: bool = False
    paid_but_pending: bool = False
    stale_price_bug: bool = False

    # 6. Abnormal Behavior
    memory_leak: bool = False
    leak_chunks: list[bytearray] = field(default_factory=list)
    simulated_leaked_bytes: int = 0
    latency_drift: bool = False
    latency_drift_seconds: float = 0.0
    traffic_drop_to_zero: bool = False
    login_burst: bool = False
    queue_backlog: bool = False
    simulated_queue_depth: int = 0

    def next_unhandled_should_fail(self) -> bool:
        with self._lock:
            if not self.unhandled_exception:
                return False
            self._unhandled_counter += 1
            # Intermittent: fails on odd calls (1st, 3rd, 5th...) so tests and traffic see realistic bursts
            return self._unhandled_counter % 2 == 1

    def active_scenarios(self) -> list[str]:
        with self._lock:
            names = [
                "unhandled_exception",
                "infinite_loop_hang",
                "bad_razorpay_secret",
                "missing_env_var",
                "wrong_db_url",
                "db_pool_exhaustion",
                "razorpay_timeout",
                "llm_rate_limit",
                "disk_full_simulation",
                "bad_release",
                "failed_migration",
                "double_booking",
                "paid_but_pending",
                "stale_price_bug",
                "memory_leak",
                "latency_drift",
                "traffic_drop_to_zero",
                "login_burst",
                "queue_backlog",
            ]
            active: list[str] = []
            for name in names:
                val = getattr(self, name)
                if bool(val):
                    active.append(name)
            return active


chaos_state = ChaosState()
