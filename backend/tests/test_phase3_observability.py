from __future__ import annotations

import logging

from app.config import runtime_config
from app.observability.logging import log_ring_buffer, mask_pii
from app.services import razorpay_service


def test_health_contract_and_503_when_unhealthy(client) -> None:
    tc, _ = client
    resp = tc.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] in ("healthy", "degraded")
    assert body["version"] == runtime_config.app_version
    assert "git_sha" in body
    assert "deployed_at" in body
    assert isinstance(body["uptime_seconds"], (int, float))
    assert set(body["checks"].keys()) == {
        "database",
        "razorpay",
        "llm_api",
        "config",
        "disk",
        "memory",
    }
    for check in body["checks"].values():
        assert set(check.keys()) == {"status", "latency_ms", "detail"}

    # Missing required env var must return HTTP 503
    runtime_config.hidden_env_vars.add("RAZORPAY_KEY_SECRET")
    try:
        bad = tc.get("/health")
        assert bad.status_code == 503
        assert bad.json()["status"] == "unhealthy"
        assert bad.json()["checks"]["config"]["status"] == "unhealthy"
    finally:
        runtime_config.hidden_env_vars.clear()


def test_metrics_contract_all_required_series_present(client) -> None:
    tc, _ = client
    movies = tc.get("/movies").json()
    show_id = movies[0]["shows"][0]["id"]
    seat_id = tc.get(f"/shows/{show_id}/seats").json()["seats"][0]["id"]
    b = tc.post(
        "/bookings",
        json={
            "show_id": show_id,
            "seat_ids": [seat_id],
            "customer_name": "Meera",
            "customer_email": "meera@example.com",
            "customer_phone": "+919888777666",
        },
    ).json()
    sig = razorpay_service.compute_payment_signature(b["razorpay_order_id"], "pay_m_001")
    tc.post(
        "/payments/verify",
        json={
            "razorpay_order_id": b["razorpay_order_id"],
            "razorpay_payment_id": "pay_m_001",
            "razorpay_signature": sig,
        },
    )

    metrics_resp = tc.get("/metrics")
    assert metrics_resp.status_code == 200
    text = metrics_resp.text

    required_metrics = [
        "http_requests_total",
        "http_request_duration_seconds",
        "app_errors_total",
        "process_resident_memory_bytes",
        "process_cpu_seconds_total",
        "app_restarts_total",
        "app_start_time_seconds",
        "db_pool_in_use",
        "db_pool_size",
        "db_query_duration_seconds",
        "db_up",
        "razorpay_requests_total",
        "razorpay_latency_seconds",
        "razorpay_up",
        "llm_requests_total",
        "llm_latency_seconds",
        "webhook_events_total",
        "bookings_total",
        "invariant_paid_but_pending_bookings",
        "invariant_duplicate_seat_bookings",
        "invariant_orphan_payments",
        "invariant_expired_holds_not_released",
        "app_info",
        "failed_logins_total",
        "queue_depth",
    ]
    for metric_name in required_metrics:
        assert metric_name in text, f"Missing Prometheus metric: {metric_name}"


def test_structured_logs_request_id_and_pii_masking(client) -> None:
    tc, _ = client
    log_ring_buffer.clear()

    rid = "req-trace-12345"
    resp = tc.get("/movies", headers={"X-Request-ID": rid})
    assert resp.status_code == 200
    assert resp.headers.get("X-Request-ID") == rid

    # Check PII masking helper & structured log fields
    masked = mask_pii("User arjun@example.com phone +919876543210 secret=supersecret pt_live_abc123")
    assert "arjun@example.com" not in masked
    assert "9876543210" not in masked
    assert "supersecret" not in masked
    assert "pt_live_abc123" not in masked

    test_logger = logging.getLogger("dont_trust.test")
    test_logger.info("Booking contact karthik@example.com +919123456789")

    logs_resp = tc.get(f"/logs?request_id={rid}")
    assert logs_resp.status_code == 200
    entries = logs_resp.json()["logs"]
    assert len(entries) >= 1
    entry = entries[0]
    expected_fields = {
        "ts",
        "level",
        "logger",
        "message",
        "request_id",
        "endpoint",
        "method",
        "status",
        "duration_ms",
        "error_type",
        "error",
        "stack",
        "booking_id",
        "payment_id",
        "version",
    }
    assert expected_fields.issubset(entry.keys())
    assert entry["request_id"] == rid

    # Check PII never appears raw in /logs
    all_logs = tc.get("/logs?limit=50").json()["logs"]
    serialized = str(all_logs)
    assert "karthik@example.com" not in serialized
    assert "9123456789" not in serialized


def test_recent_and_logs_recent_endpoints(client) -> None:
    tc, _ = client
    tc.get("/movies")
    r1 = tc.get("/recent?limit=20")
    r2 = tc.get("/logs/recent?limit=20")
    assert r1.status_code == 200
    assert r2.status_code == 200
    body = r1.json()
    assert body["count"] >= 2
    kinds = {item["kind"] for item in body["items"]}
    assert "request" in kinds
    assert "event" in kinds
    event_types = {e["event_type"] for e in body["events"]}
    assert "restart" in event_types
