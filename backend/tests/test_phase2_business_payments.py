from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.config import validate_razorpay_test_mode
from app.db.models import Booking
from app.services import razorpay_service


def test_movies_and_seats_listing(client) -> None:
    tc, _ = client
    resp = tc.get("/movies")
    assert resp.status_code == 200
    movies = resp.json()
    assert len(movies) == 5
    assert sum(len(m["shows"]) for m in movies) == 15

    show_id = movies[0]["shows"][0]["id"]
    seats_resp = tc.get(f"/shows/{show_id}/seats")
    assert seats_resp.status_code == 200
    data = seats_resp.json()
    assert len(data["seats"]) == 50
    assert data["available_count"] == 50


def test_booking_and_payment_verify_happy_path(client) -> None:
    tc, _ = client
    movies = tc.get("/movies").json()
    show_id = movies[0]["shows"][0]["id"]
    seats = tc.get(f"/shows/{show_id}/seats").json()["seats"]
    target_seats = [seats[0]["id"], seats[25]["id"]]  # Classic (15000) + Prime (22000)

    booking_resp = tc.post(
        "/bookings",
        json={
            "show_id": show_id,
            "seat_ids": target_seats,
            "customer_name": "Karthik Subramanian",
            "customer_email": "karthik@example.com",
            "customer_phone": "+919876543210",
        },
    )
    assert booking_resp.status_code == 201
    booking = booking_resp.json()
    assert booking["status"] == "PENDING"
    assert booking["amount_paise"] == 15000 + 22000
    assert booking["razorpay_order_id"].startswith("order_")
    assert len(booking["seats"]) == 2

    # Conflicting booking on held seat must fail with 409
    conflict = tc.post(
        "/bookings",
        json={
            "show_id": show_id,
            "seat_ids": [target_seats[0]],
            "customer_name": "Another User",
            "customer_email": "other@example.com",
            "customer_phone": "+919876500000",
        },
    )
    assert conflict.status_code == 409

    # Bad signature must fail with 400
    bad_verify = tc.post(
        "/payments/verify",
        json={
            "razorpay_order_id": booking["razorpay_order_id"],
            "razorpay_payment_id": "pay_unit_001",
            "razorpay_signature": "deadbeef",
        },
    )
    assert bad_verify.status_code == 400

    # Valid signature confirms booking
    sig = razorpay_service.compute_payment_signature(booking["razorpay_order_id"], "pay_unit_001")
    ok_verify = tc.post(
        "/payments/verify",
        json={
            "razorpay_order_id": booking["razorpay_order_id"],
            "razorpay_payment_id": "pay_unit_001",
            "razorpay_signature": sig,
        },
    )
    assert ok_verify.status_code == 200
    assert ok_verify.json()["status"] == "CONFIRMED"

    fetched = tc.get(f"/bookings/{booking['id']}").json()
    assert fetched["status"] == "CONFIRMED"


def test_webhook_captured_idempotent_and_failed_releases_seat(client) -> None:
    tc, _ = client
    movies = tc.get("/movies").json()
    show_id = movies[0]["shows"][1]["id"]
    seats = tc.get(f"/shows/{show_id}/seats").json()["seats"]

    # Booking 1 -> payment.captured webhook (and duplicate replay)
    b1 = tc.post(
        "/bookings",
        json={
            "show_id": show_id,
            "seat_ids": [seats[0]["id"]],
            "customer_name": "Ananya",
            "customer_email": "ananya@example.com",
            "customer_phone": "+919111222333",
        },
    ).json()

    cap_payload = {
        "event": "payment.captured",
        "payload": {
            "payment": {
                "entity": {
                    "id": "pay_wh_001",
                    "order_id": b1["razorpay_order_id"],
                    "amount": b1["amount_paise"],
                    "email": "ananya@example.com",
                    "contact": "+919111222333",
                }
            }
        },
    }
    raw_cap = json.dumps(cap_payload).encode("utf-8")
    sig_cap = razorpay_service.compute_webhook_signature(raw_cap)

    wh1 = tc.post(
        "/webhooks/razorpay",
        content=raw_cap,
        headers={
            "Content-Type": "application/json",
            "X-Razorpay-Signature": sig_cap,
            "X-Razorpay-Event-Id": "evt_cap_001",
        },
    )
    assert wh1.status_code == 200
    assert wh1.json()["idempotent"] is False
    assert tc.get(f"/bookings/{b1['id']}").json()["status"] == "CONFIRMED"

    # Replay same event_id -> idempotent
    wh2 = tc.post(
        "/webhooks/razorpay",
        content=raw_cap,
        headers={
            "Content-Type": "application/json",
            "X-Razorpay-Signature": sig_cap,
            "X-Razorpay-Event-Id": "evt_cap_001",
        },
    )
    assert wh2.status_code == 200
    assert wh2.json()["idempotent"] is True

    # Booking 2 -> payment.failed webhook marks FAILED & frees seat
    b2 = tc.post(
        "/bookings",
        json={
            "show_id": show_id,
            "seat_ids": [seats[1]["id"]],
            "customer_name": "Vikram",
            "customer_email": "vikram@example.com",
            "customer_phone": "+919222333444",
        },
    ).json()

    fail_payload = {
        "event": "payment.failed",
        "payload": {
            "payment": {
                "entity": {
                    "id": "pay_wh_fail_001",
                    "order_id": b2["razorpay_order_id"],
                    "error_description": "Bank declined test transaction",
                }
            }
        },
    }
    raw_fail = json.dumps(fail_payload).encode("utf-8")
    sig_fail = razorpay_service.compute_webhook_signature(raw_fail)

    wh_fail = tc.post(
        "/webhooks/razorpay",
        content=raw_fail,
        headers={
            "Content-Type": "application/json",
            "X-Razorpay-Signature": sig_fail,
            "X-Razorpay-Event-Id": "evt_fail_001",
        },
    )
    assert wh_fail.status_code == 200
    assert tc.get(f"/bookings/{b2['id']}").json()["status"] == "FAILED"

    # Seat 1 is bookable again now
    rebook = tc.post(
        "/bookings",
        json={
            "show_id": show_id,
            "seat_ids": [seats[1]["id"]],
            "customer_name": "Vikram Retry",
            "customer_email": "vikram@example.com",
            "customer_phone": "+919222333444",
        },
    )
    assert rebook.status_code == 201


def test_expired_hold_releases_seat_and_live_key_rejected(client) -> None:
    tc, factory = client
    movies = tc.get("/movies").json()
    show_id = movies[0]["shows"][2]["id"]
    seat_id = tc.get(f"/shows/{show_id}/seats").json()["seats"][5]["id"]

    b = tc.post(
        "/bookings",
        json={
            "show_id": show_id,
            "seat_ids": [seat_id],
            "customer_name": "Hold Timeout",
            "customer_email": "hold@example.com",
            "customer_phone": "+919000011111",
        },
    ).json()

    # Fast-forward hold expiry in DB
    with factory() as db:
        row = db.scalar(select(Booking).where(Booking.id == b["id"]))
        assert row is not None
        row.hold_expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        db.commit()

    # Fetching booking/seats releases expired hold automatically
    assert tc.get(f"/bookings/{b['id']}").json()["status"] == "EXPIRED"
    seats_after = tc.get(f"/shows/{show_id}/seats").json()["seats"]
    target = next(s for s in seats_after if s["id"] == seat_id)
    assert target["status"] == "AVAILABLE"

    # Live key guard must refuse to start
    with pytest.raises(RuntimeError, match="Live Razorpay key detected"):
        validate_razorpay_test_mode("rzp_live_forbidden123")
