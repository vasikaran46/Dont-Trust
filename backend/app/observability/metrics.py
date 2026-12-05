from __future__ import annotations

import os
import time
from typing import Iterable

import psutil
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily
from prometheus_client.registry import Collector

from app.config import runtime_config
from app.db.session import get_pool_stats
from app.services.chaos_state import chaos_state

REGISTRY = CollectorRegistry(auto_describe=True)
_PROCESS = psutil.Process(os.getpid())


class ProcessMetricsCollector(Collector):
    """Cross-platform process RSS memory and CPU seconds collector (works on Windows & Linux)."""

    def collect(self) -> Iterable[GaugeMetricFamily | CounterMetricFamily]:
        rss_bytes = float(_PROCESS.memory_info().rss) + float(chaos_state.simulated_leaked_bytes)
        mem = GaugeMetricFamily(
            "process_resident_memory_bytes",
            "Resident memory size in bytes.",
        )
        mem.add_metric([], rss_bytes)
        yield mem

        cpu_times = _PROCESS.cpu_times()
        cpu_total = float(cpu_times.user + cpu_times.system)
        cpu = CounterMetricFamily(
            "process_cpu_seconds_total",
            "Total user and system CPU time spent in seconds.",
        )
        cpu.add_metric([], cpu_total)
        yield cpu


REGISTRY.register(ProcessMetricsCollector())

# HTTP & error metrics
HTTP_REQUESTS_TOTAL = Counter(
    "http_requests_total",
    "Total HTTP requests handled",
    ["method", "endpoint", "status"],
    registry=REGISTRY,
)

HTTP_REQUEST_DURATION_SECONDS = Histogram(
    "http_request_duration_seconds",
    "HTTP request duration in seconds",
    ["endpoint"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0),
    registry=REGISTRY,
)

APP_ERRORS_TOTAL = Counter(
    "app_errors_total",
    "Total application errors",
    ["endpoint", "error_type"],
    registry=REGISTRY,
)

APP_RESTARTS_TOTAL = Counter(
    "app_restarts_total",
    "Total application restarts observed",
    registry=REGISTRY,
)

APP_START_TIME_SECONDS = Gauge(
    "app_start_time_seconds",
    "Unix timestamp when this process started",
    registry=REGISTRY,
)

# DB metrics
DB_POOL_IN_USE = Gauge(
    "db_pool_in_use",
    "SQLAlchemy connection pool connections currently checked out",
    registry=REGISTRY,
)

DB_POOL_SIZE = Gauge(
    "db_pool_size",
    "SQLAlchemy connection pool capacity",
    registry=REGISTRY,
)

DB_QUERY_DURATION_SECONDS = Histogram(
    "db_query_duration_seconds",
    "Database SQL execution duration in seconds",
    buckets=(0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 3.0),
    registry=REGISTRY,
)

DB_UP = Gauge(
    "db_up",
    "Whether the database is reachable (1=up, 0=down)",
    registry=REGISTRY,
)

# Razorpay metrics
RAZORPAY_REQUESTS_TOTAL = Counter(
    "razorpay_requests_total",
    "Total Razorpay requests by outcome",
    ["outcome"],
    registry=REGISTRY,
)

RAZORPAY_LATENCY_SECONDS = Histogram(
    "razorpay_latency_seconds",
    "Razorpay API call latency in seconds",
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
    registry=REGISTRY,
)

RAZORPAY_UP = Gauge(
    "razorpay_up",
    "Whether Razorpay dependency is healthy (1=up, 0=down)",
    registry=REGISTRY,
)

# LLM metrics
LLM_REQUESTS_TOTAL = Counter(
    "llm_requests_total",
    "Total LLM API calls by outcome",
    ["outcome"],
    registry=REGISTRY,
)

LLM_LATENCY_SECONDS = Histogram(
    "llm_latency_seconds",
    "LLM API call latency in seconds",
    buckets=(0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 20.0),
    registry=REGISTRY,
)

# Webhook & booking metrics
WEBHOOK_EVENTS_TOTAL = Counter(
    "webhook_events_total",
    "Total webhook events received",
    ["event", "outcome"],
    registry=REGISTRY,
)

BOOKINGS_TOTAL = Counter(
    "bookings_total",
    "Total booking state transitions",
    ["status"],
    registry=REGISTRY,
)

# Invariant gauges (refreshed every 30s)
INVARIANT_PAID_BUT_PENDING = Gauge(
    "invariant_paid_but_pending_bookings",
    "Count of bookings still HELD or PENDING despite a CAPTURED payment",
    registry=REGISTRY,
)

INVARIANT_DUPLICATE_SEAT_BOOKINGS = Gauge(
    "invariant_duplicate_seat_bookings",
    "Count of (show_id, seat_id) pairs with more than one active booking",
    registry=REGISTRY,
)

INVARIANT_ORPHAN_PAYMENTS = Gauge(
    "invariant_orphan_payments",
    "Count of captured payments with missing or non-active/failed booking",
    registry=REGISTRY,
)

INVARIANT_EXPIRED_HOLDS_NOT_RELEASED = Gauge(
    "invariant_expired_holds_not_released",
    "Count of unpaid HELD/PENDING bookings past hold_expires_at",
    registry=REGISTRY,
)

APP_INFO = Gauge(
    "app_info",
    "Application version and git SHA metadata",
    ["version", "git_sha"],
    registry=REGISTRY,
)

FAILED_LOGINS_TOTAL = Counter(
    "failed_logins_total",
    "Total failed authentication attempts",
    registry=REGISTRY,
)

QUEUE_DEPTH = Gauge(
    "queue_depth",
    "Current background booking/fulfillment queue depth",
    registry=REGISTRY,
)


def sync_app_info() -> None:
    APP_INFO.clear()
    APP_INFO.labels(
        version=runtime_config.app_version,
        git_sha=runtime_config.git_sha,
    ).set(1)


def init_startup_metrics(historical_restarts: int = 0) -> None:
    APP_START_TIME_SECONDS.set(time.time())
    sync_app_info()
    DB_UP.set(1)
    RAZORPAY_UP.set(1)
    QUEUE_DEPTH.set(0)
    # Initialize baseline zero-value series for labeled counters so PromQL queries never miss series
    for status_name in ("HELD", "PENDING", "CONFIRMED", "FAILED", "EXPIRED"):
        BOOKINGS_TOTAL.labels(status=status_name)
    for outcome in ("success", "timeout", "error", "signature_error", "circuit_open"):
        RAZORPAY_REQUESTS_TOTAL.labels(outcome=outcome)
    for outcome in ("success", "rate_limited", "error"):
        LLM_REQUESTS_TOTAL.labels(outcome=outcome)
    for evt in ("payment.captured", "payment.failed"):
        for out in ("processed", "duplicate", "error", "invalid_signature"):
            WEBHOOK_EVENTS_TOTAL.labels(event=evt, outcome=out)

    # Hydrate restarts count cleanly on fresh process boot
    current = APP_RESTARTS_TOTAL._value.get()
    target = max(1, historical_restarts)
    if target > current:
        APP_RESTARTS_TOTAL.inc(target - current)
    in_use, size = get_pool_stats()
    DB_POOL_IN_USE.set(in_use)
    DB_POOL_SIZE.set(size)


def record_pool_stats(in_use: int, size: int) -> None:
    DB_POOL_IN_USE.set(in_use)
    DB_POOL_SIZE.set(size)


def record_query_duration(duration_s: float) -> None:
    DB_QUERY_DURATION_SECONDS.observe(duration_s)


def record_razorpay_call(outcome: str, duration_s: float, is_up: bool) -> None:
    RAZORPAY_REQUESTS_TOTAL.labels(outcome=outcome).inc()
    RAZORPAY_LATENCY_SECONDS.observe(duration_s)
    RAZORPAY_UP.set(1 if is_up else 0)


def record_llm_call(outcome: str, duration_s: float) -> None:
    LLM_REQUESTS_TOTAL.labels(outcome=outcome).inc()
    LLM_LATENCY_SECONDS.observe(duration_s)


def record_booking_transition(status: str) -> None:
    BOOKINGS_TOTAL.labels(status=status).inc()


def record_webhook_outcome(event: str, outcome: str) -> None:
    WEBHOOK_EVENTS_TOTAL.labels(event=event, outcome=outcome).inc()


def record_failed_login() -> None:
    FAILED_LOGINS_TOTAL.inc()


def render_metrics() -> tuple[bytes, str]:
    in_use, size = get_pool_stats()
    DB_POOL_IN_USE.set(in_use)
    DB_POOL_SIZE.set(size)
    if chaos_state.queue_backlog:
        QUEUE_DEPTH.set(chaos_state.simulated_queue_depth)
    return generate_latest(REGISTRY), CONTENT_TYPE_LATEST
