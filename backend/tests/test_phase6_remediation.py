from __future__ import annotations

import json

from app.config import settings
from app.routers import admin as admin_router
from app.services import razorpay_service
from app.services.invariant_service import refresh_invariants_safe


def _admin_headers() -> dict[str, str]:
    return {"X-Admin-Key": settings.admin_api_key}


def test_admin_auth_required(client) -> None:
    tc, _ = client
    assert tc.post("/admin/reconcile").status_code == 401
    assert tc.post("/admin/rollback").status_code == 401
    assert tc.get("/admin/config", headers={"X-Admin-Key": "wrong"}).status_code == 401
    assert tc.post("/admin/config/rollback").status_code == 401
    assert tc.post("/admin/restart").status_code == 401


def test_admin_reconcile_heals_paid_but_pending(client) -> None:
    tc, factory = client
    movies = tc.get("/movies").json()
    show_id = movies[0]["shows"][0]["id"]
    seat_id = tc.get(f"/shows/{show_id}/seats").json()["seats"][0]["id"]

    tc.post("/chaos/paid_but_pending")
    b = tc.post(
        "/bookings",
        json={
            "show_id": show_id,
            "seat_ids": [seat_id],
            "customer_name": "Reconcile User",
            "customer_email": "rec@example.com",
            "customer_phone": "+919000010001",
        },
    ).json()
    sig = razorpay_service.compute_payment_signature(b["razorpay_order_id"], "pay_rec_001")
    tc.post(
        "/payments/verify",
        json={
            "razorpay_order_id": b["razorpay_order_id"],
            "razorpay_payment_id": "pay_rec_001",
            "razorpay_signature": sig,
        },
    )
    refresh_invariants_safe(factory)
    assert "invariant_paid_but_pending_bookings 1.0" in tc.get("/metrics").text

    # Sentinel calls /admin/reconcile WITHOUT calling /chaos/reset
    rec = tc.post("/admin/reconcile", headers=_admin_headers(), json={"changed_by": "sentinel"})
    assert rec.status_code == 200
    assert rec.json()["reconciled_confirmed_count"] == 1
    assert "invariant_paid_but_pending_bookings 0.0" in tc.get("/metrics").text
    assert tc.get(f"/bookings/{b['id']}").json()["status"] == "CONFIRMED"

    tc.post("/chaos/reset")


def test_admin_rollback_heals_bad_release(client) -> None:
    tc, factory = client
    movies = tc.get("/movies").json()
    show_id = movies[0]["shows"][0]["id"]
    seat_id = tc.get(f"/shows/{show_id}/seats").json()["seats"][1]["id"]

    tc.post("/chaos/bad_release")
    b = tc.post(
        "/bookings",
        json={
            "show_id": show_id,
            "seat_ids": [seat_id],
            "customer_name": "Rollback User",
            "customer_email": "rb@example.com",
            "customer_phone": "+919000010002",
        },
    ).json()

    payload = {
        "event": "payment.captured",
        "payload": {
            "payment": {
                "entity": {
                    "id": "pay_rb_001",
                    "order_id": b["razorpay_order_id"],
                    "amount": b["amount_paise"],
                }
            }
        },
    }
    raw = json.dumps(payload).encode("utf-8")
    sig = razorpay_service.compute_webhook_signature(raw)
    assert (
        tc.post(
            "/webhooks/razorpay",
            content=raw,
            headers={
                "Content-Type": "application/json",
                "X-Razorpay-Signature": sig,
                "X-Razorpay-Event-Id": "evt_rb_001",
            },
        ).status_code
        == 500
    )

    # Apply release rollback + reconcile via Sentinel hook
    rb = tc.post(
        "/admin/rollback",
        headers=_admin_headers(),
        json={"reconcile": True, "changed_by": "sentinel"},
    )
    assert rb.status_code == 200
    body = rb.json()
    assert body["rolled_back"] is True
    assert body["version"] == "1.0.0"
    assert body["bad_release_active"] is False
    assert body["reconcile"]["reconciled_confirmed_count"] == 1
    assert tc.get(f"/bookings/{b['id']}").json()["status"] == "CONFIRMED"

    # Webhook retry succeeds now after rollback
    payload2 = {
        "event": "payment.captured",
        "payload": {
            "payment": {
                "entity": {
                    "id": "pay_rb_001",
                    "order_id": b["razorpay_order_id"],
                    "amount": b["amount_paise"],
                }
            }
        },
    }
    raw2 = json.dumps(payload2).encode("utf-8")
    sig2 = razorpay_service.compute_webhook_signature(raw2)
    wh_ok = tc.post(
        "/webhooks/razorpay",
        content=raw2,
        headers={
            "Content-Type": "application/json",
            "X-Razorpay-Signature": sig2,
            "X-Razorpay-Event-Id": "evt_rb_002",
        },
    )
    assert wh_ok.status_code == 200


def test_admin_config_rollback_and_circuit_breaker(client, monkeypatch) -> None:
    tc, _ = client
    movies = tc.get("/movies").json()
    show_id = movies[0]["shows"][0]["id"]
    seats = tc.get(f"/shows/{show_id}/seats").json()["seats"]

    # Inject bad_razorpay_secret + missing_env_var + wrong_db_url
    tc.post("/chaos/bad_razorpay_secret")
    tc.post("/chaos/missing_env_var", json={"key": "ADAPTION_API_KEY"})
    tc.post("/chaos/wrong_db_url")
    assert tc.get("/health").status_code == 503

    # Rollback to last-known-good config baseline
    rb_cfg = tc.post("/admin/config/rollback", headers=_admin_headers())
    assert rb_cfg.status_code == 200
    assert rb_cfg.json()["rolled_back"] is True
    assert tc.get("/health").status_code == 200

    # Verify circuit breaker trips open on repeated razorpay_timeout failures
    tc.post(
        "/admin/config",
        headers=_admin_headers(),
        json={"razorpay_circuit_breaker_enabled": True},
    )
    tc.post("/chaos/razorpay_timeout")
    resp1 = tc.post(
        "/bookings",
        json={
            "show_id": show_id,
            "seat_ids": [seats[20]["id"]],
            "customer_name": "CB Test",
            "customer_email": "cb@example.com",
            "customer_phone": "+919000020000",
        },
    )
    assert resp1.status_code == 504
    # Next request fails fast with 503 circuit open
    resp2 = tc.post(
        "/bookings",
        json={
            "show_id": show_id,
            "seat_ids": [seats[21]["id"]],
            "customer_name": "CB Test 2",
            "customer_email": "cb2@example.com",
            "customer_phone": "+919000020001",
        },
    )
    assert resp2.status_code == 503
    assert 'razorpay_requests_total{outcome="circuit_open"}' in tc.get("/metrics").text
    tc.post("/chaos/reset")

    # Verify /admin/restart invokes clean restart hook (mocked exit so pytest stays alive)
    exit_calls: list[int] = []
    monkeypatch.setattr(admin_router, "_perform_process_exit", lambda code=42: exit_calls.append(code))
    rst = tc.post("/admin/restart", headers=_admin_headers())
    assert rst.status_code == 202
    assert rst.json()["exit_code"] == 42
    assert exit_calls == [42]


def _recovery_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {settings.recovery_token}"}


def test_recovery_execute_auth_and_actions(client, monkeypatch) -> None:
    tc, factory = client

    # Auth required
    assert tc.post("/recovery/execute", json={"action": "auto"}).status_code == 401
    assert (
        tc.post(
            "/recovery/execute",
            headers={"Authorization": "Bearer wrong-token"},
            json={"action": "auto"},
        ).status_code
        == 401
    )

    movies = tc.get("/movies").json()
    show_id = movies[0]["shows"][0]["id"]
    seats = tc.get(f"/shows/{show_id}/seats").json()["seats"]

    # 1. Recover bad_release via scenario action
    tc.post("/chaos/bad_release")
    b = tc.post(
        "/bookings",
        json={
            "show_id": show_id,
            "seat_ids": [seats[30]["id"]],
            "customer_name": "RecAgent",
            "customer_email": "recagent@example.com",
            "customer_phone": "+919000030001",
        },
    ).json()
    payload = {
        "event": "payment.captured",
        "payload": {
            "payment": {
                "entity": {
                    "id": "pay_rec_ag_1",
                    "order_id": b["razorpay_order_id"],
                    "amount": b["amount_paise"],
                }
            }
        },
    }
    raw = json.dumps(payload).encode("utf-8")
    sig = razorpay_service.compute_webhook_signature(raw)
    assert (
        tc.post(
            "/webhooks/razorpay",
            content=raw,
            headers={
                "Content-Type": "application/json",
                "X-Razorpay-Signature": sig,
                "X-Razorpay-Event-Id": "evt_rec_ag_1",
            },
        ).status_code
        == 500
    )

    rec_rel = tc.post(
        "/recovery/execute",
        headers=_recovery_headers(),
        json={"action": "rollback", "reason": "bad_release webhook failures"},
    )
    assert rec_rel.status_code == 200
    assert rec_rel.json()["ok"] is True
    assert rec_rel.json()["version"] == "1.0.0"
    assert tc.get(f"/bookings/{b['id']}").json()["status"] == "CONFIRMED"

    # 2. Recover traffic_drop_to_zero + wrong_db_url + double_booking via action='auto'
    tc.post("/chaos/double_booking")
    tc.post(
        "/bookings",
        json={"show_id": show_id, "seat_ids": [seats[31]["id"]], "customer_name": "D1", "customer_email": "d1@example.com", "customer_phone": "+919000030002"},
    )
    tc.post(
        "/bookings",
        json={"show_id": show_id, "seat_ids": [seats[31]["id"]], "customer_name": "D2", "customer_email": "d2@example.com", "customer_phone": "+919000030003"},
    )
    tc.post("/chaos/wrong_db_url")
    tc.post("/chaos/traffic_drop_to_zero")

    # /recovery/execute remains reachable even under traffic_drop_to_zero & wrong_db_url
    auto_rec = tc.post(
        "/recovery/execute",
        headers=_recovery_headers(),
        json={"action": "auto", "actor": "sentinel-ai"},
    )
    assert auto_rec.status_code == 200
    body = auto_rec.json()
    assert body["ok"] is True
    assert body["active_scenarios"] == []
    assert tc.get("/movies").status_code == 200
    assert tc.get("/health").status_code == 200
    refresh_invariants_safe(factory)
    assert "invariant_duplicate_seat_bookings 0.0" in tc.get("/metrics").text

    # 3. Verify restart action via /recovery/execute
    exit_calls: list[int] = []
    monkeypatch.setattr(admin_router, "_perform_process_exit", lambda code=42: exit_calls.append(code))
    rst = tc.post(
        "/recovery/execute",
        headers=_recovery_headers(),
        json={"action": "restart", "reason": "clear memory leak"},
    )
    assert rst.status_code == 202 or rst.status_code == 200
    assert rst.json()["restarting"] is True
    assert exit_calls == [42]

    # Audit trail recorded in /recent
    events = tc.get("/recent?limit=20").json()["events"]
    assert any(e["event_type"] == "recovery_executed" for e in events)
