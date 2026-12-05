from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from app.db.models import Booking, Payment
from app.db.session import is_wrong_db_url_simulated
from app.observability.metrics import (
    BOOKINGS_TOTAL,
    INVARIANT_DUPLICATE_SEAT_BOOKINGS,
    INVARIANT_EXPIRED_HOLDS_NOT_RELEASED,
    INVARIANT_ORPHAN_PAYMENTS,
    INVARIANT_PAID_BUT_PENDING,
)


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def compute_invariants(db: Session) -> dict[str, int]:
    """Evaluate all 4 data-integrity invariants and update Prometheus gauges."""
    now = datetime.now(timezone.utc)

    # 1. Paid but pending bookings
    captured_orders = {
        row
        for row in db.scalars(
            select(Payment.razorpay_order_id).where(Payment.status == "CAPTURED")
        ).all()
        if row
    }
    captured_booking_ids = {
        row
        for row in db.scalars(
            select(Payment.booking_id).where(Payment.status == "CAPTURED")
        ).all()
        if row
    }

    pending_rows = db.scalars(
        select(Booking).where(Booking.status.in_(("HELD", "PENDING")))
    ).all()

    paid_but_pending = 0
    expired_not_released = 0
    for b in pending_rows:
        is_paid = (b.razorpay_order_id in captured_orders) or (b.id in captured_booking_ids)
        if is_paid:
            paid_but_pending += 1
        elif _as_utc(b.hold_expires_at) < now:
            expired_not_released += 1

    # 2. Duplicate active seat bookings on same (show_id, seat_id)
    dup_rows = db.execute(
        select(Booking.show_id, Booking.seat_id, func.count(Booking.id))
        .where(Booking.status.in_(("HELD", "PENDING", "CONFIRMED")))
        .group_by(Booking.show_id, Booking.seat_id)
        .having(func.count(Booking.id) > 1)
    ).all()
    duplicate_seat_bookings = len(dup_rows)

    # 3. Orphan captured payments (no active/confirmed booking linked)
    captured_payments = db.scalars(select(Payment).where(Payment.status == "CAPTURED")).all()
    orphan_payments = 0
    for p in captured_payments:
        linked = db.scalars(
            select(Booking).where(
                (Booking.id == p.booking_id) | (Booking.razorpay_order_id == p.razorpay_order_id)
            )
        ).all()
        valid_linked = [b for b in linked if b.status in ("HELD", "PENDING", "CONFIRMED")]
        if not valid_linked:
            orphan_payments += 1

    INVARIANT_PAID_BUT_PENDING.set(paid_but_pending)
    INVARIANT_DUPLICATE_SEAT_BOOKINGS.set(duplicate_seat_bookings)
    INVARIANT_ORPHAN_PAYMENTS.set(orphan_payments)
    INVARIANT_EXPIRED_HOLDS_NOT_RELEASED.set(expired_not_released)

    return {
        "paid_but_pending_bookings": paid_but_pending,
        "duplicate_seat_bookings": duplicate_seat_bookings,
        "orphan_payments": orphan_payments,
        "expired_holds_not_released": expired_not_released,
    }


def refresh_invariants_safe(session_factory: Any) -> dict[str, int] | None:
    if is_wrong_db_url_simulated():
        return None
    try:
        with session_factory() as db:
            return compute_invariants(db)
    except Exception:
        return None


def reconcile_paid_bookings(db: Session) -> dict[str, Any]:
    """Find HELD/PENDING bookings with CAPTURED payments and confirm them; expire overdue unpaid holds."""
    now = datetime.now(timezone.utc)
    captured_payments = db.scalars(select(Payment).where(Payment.status == "CAPTURED")).all()
    captured_orders = {p.razorpay_order_id for p in captured_payments if p.razorpay_order_id}
    captured_ids = {p.booking_id for p in captured_payments if p.booking_id}

    pending_bookings = db.scalars(
        select(Booking).where(Booking.status.in_(("HELD", "PENDING")))
    ).all()

    confirmed_ids: list[str] = []
    expired_ids: list[str] = []

    for b in pending_bookings:
        if (b.razorpay_order_id in captured_orders) or (b.id in captured_ids):
            b.status = "CONFIRMED"
            BOOKINGS_TOTAL.labels(status="CONFIRMED").inc()
            confirmed_ids.append(b.id)
        elif _as_utc(b.hold_expires_at) < now:
            b.status = "EXPIRED"
            BOOKINGS_TOTAL.labels(status="EXPIRED").inc()
            expired_ids.append(b.id)

    db.commit()
    invariants = compute_invariants(db)
    return {
        "reconciled_confirmed_count": len(confirmed_ids),
        "reconciled_confirmed_ids": confirmed_ids,
        "expired_holds_released_count": len(expired_ids),
        "invariants": invariants,
    }
