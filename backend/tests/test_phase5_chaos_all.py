from __future__ import annotations

import json
import time

from app.config import settings
from app.observability.logging import log_ring_buffer
from app.services import razorpay_service
from app.services.invariant_service import refresh_invariants_safe


def _first_show_and_seats(tc):
    movies = tc.get("/movies").json()
    show_id = movies[0]["shows"][0]["id"]
    seats = tc.get(f"/shows/{show_id}/seats").json()["seats"]
    return show_id, seats


def test_chaos_disabled_gate(client, monkeypatch) -> None:
    tc, _ = client
    monkeypatch.setattr(settings, "chaos_enabled", False)
    assert tc.get("/chaos/status").status_code == 403
    assert tc.post("/chaos/unhandled_exception").status_code == 403
    assert tc.post("/chaos/reset").status_code == 403


def test_category_1_runtime_application_scenarios(client) -> None:
    tc, _ = client
    show_id, seats = _first_show_and_seats(tc)

    # 1. unhandled_exception
    log_ring_buffer.clear()
    inj = tc.post("/chaos/unhandled_exception")
    assert inj.status_code == 200
    resp = tc.post(
        "/bookings",
        json={
            "show_id": show_id,
            "seat_ids": [seats[0]["id"]],
            "customer_name": "Test",
            "customer_email": "test@example.com",
            "customer_phone": "+919000000001",
        },
    )
    assert resp.status_code == 500
    assert "chaos" not in resp.text.lower()
    assert "Traceback" not in resp.text
    assert "app_errors_total" in tc.get("/metrics").text
    err_logs = tc.get("/logs?level=ERROR").json()["logs"]
    assert len(err_logs) >= 1
    assert "chaos" not in err_logs[0]["message"].lower()
    assert "KeyError" in (err_logs[0]["error_type"] or "")
    assert tc.post("/chaos/reset").status_code == 200

    # Booking recovers after reset
    ok = tc.post(
        "/bookings",
        json={
            "show_id": show_id,
            "seat_ids": [seats[1]["id"]],
            "customer_name": "Test",
            "customer_email": "test@example.com",
            "customer_phone": "+919000000001",
        },
    )
    assert ok.status_code == 201

    # 2. infinite_loop_hang
    tc.post("/chaos/infinite_loop_hang", json={"hang_seconds": 0.25})
    t0 = time.perf_counter()
    hang_resp = tc.get(f"/shows/{show_id}/seats")
    elapsed = time.perf_counter() - t0
    assert hang_resp.status_code == 504
    assert elapsed >= 0.2
    assert "chaos" not in hang_resp.text.lower()
    # /health stays fast even while hang scenario is active
    assert tc.get("/health").status_code == 200
    tc.post("/chaos/reset")
    assert tc.get(f"/shows/{show_id}/seats").status_code == 200


def test_category_2_configuration_environment_scenarios(client) -> None:
    tc, _ = client
    show_id, seats = _first_show_and_seats(tc)

    # 3. bad_razorpay_secret
    b = tc.post(
        "/bookings",
        json={
            "show_id": show_id,
            "seat_ids": [seats[2]["id"]],
            "customer_name": "Config",
            "customer_email": "cfg@example.com",
            "customer_phone": "+919000000002",
        },
    ).json()
    valid_sig = razorpay_service.compute_payment_signature(b["razorpay_order_id"], "pay_cfg_1")

    tc.post("/chaos/bad_razorpay_secret")
    bad_v = tc.post(
        "/payments/verify",
        json={
            "razorpay_order_id": b["razorpay_order_id"],
            "razorpay_payment_id": "pay_cfg_1",
            "razorpay_signature": valid_sig,
        },
    )
    assert bad_v.status_code == 400
    assert "chaos" not in bad_v.text.lower()
    assert 'razorpay_requests_total{outcome="signature_error"}' in tc.get("/metrics").text
    tc.post("/chaos/reset")

    ok_v = tc.post(
        "/payments/verify",
        json={
            "razorpay_order_id": b["razorpay_order_id"],
            "razorpay_payment_id": "pay_cfg_1",
            "razorpay_signature": valid_sig,
        },
    )
    assert ok_v.status_code == 200

    # 4. missing_env_var
    tc.post("/chaos/missing_env_var", json={"key": "ADAPTION_API_KEY"})
    h = tc.get("/health")
    assert h.status_code == 503
    assert h.json()["checks"]["config"]["status"] == "unhealthy"
    assert "chaos" not in h.text.lower()
    tc.post("/chaos/reset")
    assert tc.get("/health").status_code == 200

    # 5. wrong_db_url
    tc.post("/chaos/wrong_db_url")
    h_db = tc.get("/health")
    assert h_db.status_code == 503
    assert h_db.json()["checks"]["database"]["status"] == "unhealthy"
    m_resp = tc.get("/movies")
    assert m_resp.status_code == 503
    assert "chaos" not in m_resp.text.lower()
    assert "db_up 0.0" in tc.get("/metrics").text
    tc.post("/chaos/reset")
    assert tc.get("/health").status_code == 200
    assert tc.get("/movies").status_code == 200


def test_category_3_dependency_infrastructure_scenarios(client) -> None:
    tc, _ = client
    show_id, seats = _first_show_and_seats(tc)

    # 6. db_pool_exhaustion
    tc.post("/chaos/db_pool_exhaustion")
    metrics = tc.get("/metrics").text
    assert "db_pool_in_use 10.0" in metrics
    assert "db_pool_size 10.0" in metrics
    pool_err = tc.get("/movies")
    assert pool_err.status_code == 500
    assert "chaos" not in pool_err.text.lower()
    tc.post("/chaos/reset")
    assert tc.get("/movies").status_code == 200

    # 7. razorpay_timeout
    tc.post("/chaos/razorpay_timeout")
    rzp_fail = tc.post(
        "/bookings",
        json={
            "show_id": show_id,
            "seat_ids": [seats[3]["id"]],
            "customer_name": "Rzp",
            "customer_email": "rzp@example.com",
            "customer_phone": "+919000000003",
        },
    )
    assert rzp_fail.status_code in (503, 504)
    assert "chaos" not in rzp_fail.text.lower()
    assert tc.get("/health").json()["checks"]["razorpay"]["status"] != "healthy"
    assert "razorpay_up 0.0" in tc.get("/metrics").text
    tc.post("/chaos/reset")
    assert "razorpay_up 1.0" in tc.get("/metrics").text

    # 8. llm_rate_limit (agent returns 429 while core business stays healthy)
    tc.post("/chaos/llm_rate_limit")
    ag = tc.post("/agent/book", json={"message": "Book 1 seat for Amaran"})
    assert ag.status_code == 429
    assert "chaos" not in ag.text.lower()
    assert tc.get("/movies").status_code == 200
    assert tc.get("/health").json()["checks"]["llm_api"]["status"] == "degraded"
    assert 'llm_requests_total{outcome="rate_limited"}' in tc.get("/metrics").text
    tc.post("/chaos/reset")
    assert tc.post("/agent/book", json={"message": "Book 1 seat for Amaran"}).status_code == 200

    # 9. disk_full_simulation
    tc.post("/chaos/disk_full_simulation")
    hd = tc.get("/health")
    assert hd.status_code == 503
    assert hd.json()["checks"]["disk"]["status"] == "unhealthy"
    assert "chaos" not in hd.text.lower()
    tc.post("/chaos/reset")
    assert tc.get("/health").status_code == 200


def test_category_4_deployment_release_scenarios(client) -> None:
    tc, factory = client
    show_id, seats = _first_show_and_seats(tc)

    # 10. bad_release
    tc.post("/chaos/bad_release")
    assert 'version="1.1.0-bad"' in tc.get("/metrics").text
    recent = tc.get("/recent?limit=20").json()
    assert any(e["event_type"] == "deploy" for e in recent["events"])

    b = tc.post(
        "/bookings",
        json={
            "show_id": show_id,
            "seat_ids": [seats[4]["id"]],
            "customer_name": "BadRel",
            "customer_email": "badrel@example.com",
            "customer_phone": "+919000000004",
        },
    ).json()
    payload = {
        "event": "payment.captured",
        "payload": {"payment": {"entity": {"id": "pay_badrel_1", "order_id": b["razorpay_order_id"], "amount": b["amount_paise"]}}},
    }
    raw = json.dumps(payload).encode("utf-8")
    sig = razorpay_service.compute_webhook_signature(raw)
    wh = tc.post(
        "/webhooks/razorpay",
        content=raw,
        headers={"Content-Type": "application/json", "X-Razorpay-Signature": sig, "X-Razorpay-Event-Id": "evt_badrel_1"},
    )
    assert wh.status_code == 500
    assert "chaos" not in wh.text.lower()
    assert tc.get(f"/bookings/{b['id']}").json()["status"] == "PENDING"
    refresh_invariants_safe(factory)
    assert "invariant_paid_but_pending_bookings 1.0" in tc.get("/metrics").text
    tc.post("/chaos/reset")
    assert "invariant_paid_but_pending_bookings 0.0" in tc.get("/metrics").text
    assert tc.get(f"/bookings/{b['id']}").json()["status"] == "CONFIRMED"

    # 11. failed_migration
    tc.post("/chaos/failed_migration")
    fm = tc.post(
        "/bookings",
        json={
            "show_id": show_id,
            "seat_ids": [seats[5]["id"]],
            "customer_name": "Mig",
            "customer_email": "mig@example.com",
            "customer_phone": "+919000000005",
        },
    )
    assert fm.status_code == 500
    assert "chaos" not in fm.text.lower()
    tc.post("/chaos/reset")
    assert tc.post(
        "/bookings",
        json={
            "show_id": show_id,
            "seat_ids": [seats[5]["id"]],
            "customer_name": "Mig",
            "customer_email": "mig@example.com",
            "customer_phone": "+919000000005",
        },
    ).status_code == 201


def test_category_5_data_logic_scenarios(client) -> None:
    tc, factory = client
    show_id, seats = _first_show_and_seats(tc)

    # 12. double_booking (zero app errors, detected only via invariant gauge)
    log_ring_buffer.clear()
    tc.post("/chaos/double_booking")
    target_seat = seats[10]["id"]
    b1 = tc.post(
        "/bookings",
        json={"show_id": show_id, "seat_ids": [target_seat], "customer_name": "U1", "customer_email": "u1@example.com", "customer_phone": "+919000000010"},
    )
    b2 = tc.post(
        "/bookings",
        json={"show_id": show_id, "seat_ids": [target_seat], "customer_name": "U2", "customer_email": "u2@example.com", "customer_phone": "+919000000011"},
    )
    assert b1.status_code == 201
    assert b2.status_code == 201
    assert len(tc.get("/logs?level=ERROR").json()["logs"]) == 0
    refresh_invariants_safe(factory)
    assert "invariant_duplicate_seat_bookings 1.0" in tc.get("/metrics").text
    tc.post("/chaos/reset")
    assert "invariant_duplicate_seat_bookings 0.0" in tc.get("/metrics").text

    # 13. paid_but_pending (silent skip with HTTP 200 and zero errors logged)
    log_ring_buffer.clear()
    tc.post("/chaos/paid_but_pending")
    bp = tc.post(
        "/bookings",
        json={"show_id": show_id, "seat_ids": [seats[11]["id"]], "customer_name": "PBP", "customer_email": "pbp@example.com", "customer_phone": "+919000000012"},
    ).json()
    sig = razorpay_service.compute_payment_signature(bp["razorpay_order_id"], "pay_pbp_1")
    ver = tc.post(
        "/payments/verify",
        json={"razorpay_order_id": bp["razorpay_order_id"], "razorpay_payment_id": "pay_pbp_1", "razorpay_signature": sig},
    )
    assert ver.status_code == 200
    assert ver.json()["status"] == "PENDING"
    assert len(tc.get("/logs?level=ERROR").json()["logs"]) == 0
    refresh_invariants_safe(factory)
    assert "invariant_paid_but_pending_bookings 1.0" in tc.get("/metrics").text
    tc.post("/chaos/reset")
    assert "invariant_paid_but_pending_bookings 0.0" in tc.get("/metrics").text

    # 14. stale_price_bug (VIP seat 32000 paise silently billed as stale 10000 paise)
    vip_seat = next(s for s in seats if s["tier"] == "VIP")
    assert vip_seat["price_paise"] == 32000
    tc.post("/chaos/stale_price_bug")
    stale_b = tc.post(
        "/bookings",
        json={"show_id": show_id, "seat_ids": [vip_seat["id"]], "customer_name": "Stale", "customer_email": "stale@example.com", "customer_phone": "+919000000013"},
    )
    assert stale_b.status_code == 201
    assert stale_b.json()["amount_paise"] == 10000
    tc.post("/chaos/reset")


def test_category_6_abnormal_behavior_scenarios(client) -> None:
    tc, _ = client

    # 15. memory_leak
    before_mem = [
        float(line.split()[-1])
        for line in tc.get("/metrics").text.splitlines()
        if line.startswith("process_resident_memory_bytes ")
    ][0]
    tc.post("/chaos/memory_leak")
    after_mem = [
        float(line.split()[-1])
        for line in tc.get("/metrics").text.splitlines()
        if line.startswith("process_resident_memory_bytes ")
    ][0]
    assert after_mem > before_mem + 100_000_000
    assert tc.get("/health").json()["checks"]["memory"]["status"] == "degraded"
    tc.post("/chaos/reset")
    reset_mem = [
        float(line.split()[-1])
        for line in tc.get("/metrics").text.splitlines()
        if line.startswith("process_resident_memory_bytes ")
    ][0]
    assert reset_mem < after_mem

    # 16. latency_drift
    tc.post("/chaos/latency_drift", json={"initial_delay": 0.25})
    t0 = time.perf_counter()
    assert tc.get("/movies").status_code == 200
    assert (time.perf_counter() - t0) >= 0.2
    tc.post("/chaos/reset")

    # 17. traffic_drop_to_zero
    tc.post("/chaos/traffic_drop_to_zero")
    drop = tc.get("/movies")
    assert drop.status_code == 503
    assert "chaos" not in drop.text.lower()
    # /health, /metrics, /chaos/reset still accessible
    assert tc.get("/health").status_code == 200
    tc.post("/chaos/reset")
    assert tc.get("/movies").status_code == 200

    # 18. login_burst
    tc.post("/chaos/login_burst", json={"count": 20, "ip": "203.0.113.99"})
    assert "failed_logins_total 20.0" in tc.get("/metrics").text
    tc.post("/chaos/reset")

    # 19. queue_backlog
    tc.post("/chaos/queue_backlog")
    assert "queue_depth 35.0" in tc.get("/metrics").text
    tc.post("/chaos/reset")
    assert "queue_depth 0.0" in tc.get("/metrics").text

    # Confirm chaos_injected and chaos_reset events recorded in /recent
    recent_events = tc.get("/recent?limit=100").json()["events"]
    etypes = {e["event_type"] for e in recent_events}
    assert "chaos_injected" in etypes
    assert "chaos_reset" in etypes
