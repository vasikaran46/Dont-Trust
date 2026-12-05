from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import and_, select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, selectinload

from app.config import runtime_config, settings
from app.db.models import Booking, Movie, Payment, Seat, Show, WebhookEvent
from app.db.session import is_failed_migration_simulated
from app.observability.context import set_booking_context
from app.services import razorpay_service
from app.services.chaos_state import chaos_state

logger = logging.getLogger("dont_trust.booking")

# Optional metric callback wired in Phase 3: (status) -> None
_booking_metric_cb: Callable[[str], None] | None = None
_webhook_metric_cb: Callable[[str, str], None] | None = None
_login_metric_cb: Callable[[], None] | None = None


def set_booking_metric_callbacks(
    booking_cb: Callable[[str], None] | None = None,
    webhook_cb: Callable[[str, str], None] | None = None,
    login_cb: Callable[[], None] | None = None,
) -> None:
    global _booking_metric_cb, _webhook_metric_cb, _login_metric_cb
    _booking_metric_cb = booking_cb
    _webhook_metric_cb = webhook_cb
    _login_metric_cb = login_cb


def _record_booking_status(status: str) -> None:
    if _booking_metric_cb is not None:
        _booking_metric_cb(status)


def _record_webhook_event(event_type: str, outcome: str) -> None:
    if _webhook_metric_cb is not None:
        _webhook_metric_cb(event_type, outcome)


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class BookingNotFoundError(Exception):
    pass


class ShowNotFoundError(Exception):
    pass


class SeatNotFoundError(Exception):
    pass


class SeatUnavailableError(Exception):
    pass


class InvalidBookingRequestError(Exception):
    pass


def _mask_webhook_payload(payload: dict[str, Any]) -> str:
    """Mask PII fields before storing webhook payload in DB."""
    cloned = json.loads(json.dumps(payload))
    entity = cloned.get("payload", {}).get("payment", {}).get("entity", {})
    if isinstance(entity, dict):
        if entity.get("email"):
            email = str(entity["email"])
            local, _, domain = email.partition("@")
            entity["email"] = f"{local[:1]}***@{domain}" if domain else "***"
        if entity.get("contact"):
            contact = str(entity["contact"])
            entity["contact"] = f"******{contact[-4:]}" if len(contact) >= 4 else "******"
        if "card" in entity:
            entity["card"] = "[REDACTED]"
    return json.dumps(cloned)


def release_expired_holds(db: Session) -> int:
    """Expire unpaid HELD/PENDING bookings past hold_expires_at."""
    now = datetime.now(timezone.utc)
    stmt = select(Booking).where(Booking.status.in_(("HELD", "PENDING")))
    candidates = db.scalars(stmt).all()

    expired_count = 0
    for b in candidates:
        if _as_utc(b.hold_expires_at) < now:
            captured = db.scalar(
                select(Payment.id).where(
                    and_(
                        Payment.razorpay_order_id == b.razorpay_order_id,
                        Payment.status == "CAPTURED",
                    )
                )
            )
            if captured is not None:
                # Do not expire a booking whose payment was actually captured
                continue
            b.status = "EXPIRED"
            expired_count += 1
            _record_booking_status("EXPIRED")

    if expired_count > 0:
        db.commit()
    return expired_count


def list_movies(db: Session, language: str | None = None) -> list[dict[str, Any]]:
    stmt = select(Movie).options(selectinload(Movie.shows)).order_by(Movie.id)
    if language:
        stmt = stmt.where(Movie.language.ilike(language))
    movies = db.scalars(stmt).all()

    active_counts: dict[int, int] = {}
    active_bookings = db.scalars(
        select(Booking).where(Booking.status.in_(("HELD", "PENDING", "CONFIRMED")))
    ).all()
    now = datetime.now(timezone.utc)
    seen_seats_per_show: dict[int, set[int]] = {}
    for b in active_bookings:
        if b.status in ("HELD", "PENDING") and _as_utc(b.hold_expires_at) < now:
            continue
        seen_seats_per_show.setdefault(b.show_id, set()).add(b.seat_id)
    for show_id, seat_set in seen_seats_per_show.items():
        active_counts[show_id] = len(seat_set)

    results: list[dict[str, Any]] = []
    for m in movies:
        show_list = []
        for s in m.shows:
            taken = active_counts.get(s.id, 0)
            show_list.append(
                {
                    "id": s.id,
                    "movie_id": s.movie_id,
                    "theater_name": s.theater_name,
                    "screen_name": s.screen_name,
                    "show_time": _as_utc(s.show_time),
                    "base_price_paise": s.base_price_paise,
                    "total_seats": s.total_seats,
                    "available_seats": max(0, s.total_seats - taken),
                }
            )
        results.append(
            {
                "id": m.id,
                "title": m.title,
                "slug": m.slug,
                "language": m.language,
                "genre": m.genre,
                "duration_mins": m.duration_mins,
                "certificate": m.certificate,
                "rating": float(m.rating),
                "release_year": m.release_year,
                "synopsis": m.synopsis,
                "poster_url": m.poster_url,
                "backdrop_url": m.backdrop_url,
                "accent_color": m.accent_color,
                "shows": show_list,
            }
        )
    return results


def get_show_seats(db: Session, show_id: int) -> dict[str, Any]:
    show = db.scalar(select(Show).options(selectinload(Show.movie)).where(Show.id == show_id))
    if show is None:
        raise ShowNotFoundError(f"Show {show_id} not found")

    release_expired_holds(db)

    seats = db.scalars(select(Seat).where(Seat.show_id == show_id).order_by(Seat.id)).all()
    active_bookings = db.scalars(
        select(Booking).where(
            and_(
                Booking.show_id == show_id,
                Booking.status.in_(("HELD", "PENDING", "CONFIRMED")),
            )
        )
    ).all()

    status_by_seat: dict[int, tuple[str, datetime | None]] = {}
    for b in active_bookings:
        existing = status_by_seat.get(b.seat_id)
        if existing is None or b.status == "CONFIRMED":
            status_by_seat[b.seat_id] = (
                b.status,
                _as_utc(b.hold_expires_at) if b.status in ("HELD", "PENDING") else None,
            )

    seat_outs: list[dict[str, Any]] = []
    available_count = 0
    held_count = 0
    booked_count = 0

    for seat in seats:
        st, exp = status_by_seat.get(seat.id, ("AVAILABLE", None))
        if st == "AVAILABLE":
            available_count += 1
        elif st in ("HELD", "PENDING"):
            held_count += 1
        else:
            booked_count += 1
        seat_outs.append(
            {
                "id": seat.id,
                "show_id": seat.show_id,
                "row_label": seat.row_label,
                "seat_number": seat.seat_number,
                "seat_code": seat.seat_code,
                "tier": seat.tier,
                "price_paise": seat.price_paise,
                "status": st,
                "hold_expires_at": exp,
            }
        )

    return {
        "show": {
            "id": show.id,
            "movie_id": show.movie_id,
            "theater_name": show.theater_name,
            "screen_name": show.screen_name,
            "show_time": _as_utc(show.show_time),
            "base_price_paise": show.base_price_paise,
            "total_seats": show.total_seats,
            "available_seats": available_count,
        },
        "movie_title": show.movie.title,
        "movie_slug": show.movie.slug,
        "seats": seat_outs,
        "available_count": available_count,
        "held_count": held_count,
        "booked_count": booked_count,
    }


def _serialize_booking_group(db: Session, bookings: list[Booking]) -> dict[str, Any]:
    primary = bookings[0]
    show = db.scalar(select(Show).options(selectinload(Show.movie)).where(Show.id == primary.show_id))
    assert show is not None
    seat_map = {
        s.id: s
        for s in db.scalars(select(Seat).where(Seat.id.in_([b.seat_id for b in bookings]))).all()
    }

    seat_details = []
    total_amount = 0
    for b in bookings:
        seat = seat_map[b.seat_id]
        total_amount += b.amount_paise
        seat_details.append(
            {
                "booking_id": b.id,
                "seat_id": b.seat_id,
                "seat_code": seat.seat_code,
                "tier": seat.tier,
                "price_paise": b.amount_paise,
                "status": b.status,
            }
        )

    return {
        "id": primary.id,
        "booking_code": primary.booking_code,
        "group_id": primary.group_id,
        "show_id": primary.show_id,
        "movie_title": show.movie.title,
        "theater_name": show.theater_name,
        "screen_name": show.screen_name,
        "show_time": _as_utc(show.show_time),
        "status": primary.status,
        "amount_paise": total_amount,
        "currency": "INR",
        "razorpay_order_id": primary.razorpay_order_id,
        "razorpay_key_id": runtime_config.get_env_value("RAZORPAY_KEY_ID"),
        "hold_expires_at": _as_utc(primary.hold_expires_at),
        "seats": seat_details,
        "created_at": _as_utc(primary.created_at),
    }


def create_booking(
    db: Session,
    *,
    show_id: int,
    seat_ids: list[int],
    customer_name: str,
    customer_email: str,
    customer_phone: str,
    hold_only: bool = False,
) -> dict[str, Any]:
    # Realistic schema error during half-applied migration failure
    if is_failed_migration_simulated():
        raise OperationalError(
            "SELECT promo_discount_paise FROM bookings WHERE show_id = :show_id",
            {"show_id": show_id},
            Exception('column "promo_discount_paise" of relation "bookings" does not exist'),
        )

    # Realistic unhandled runtime exception (intermittent KeyError)
    if chaos_state.next_unhandled_should_fail():
        pricing_map: dict[str, int] = {}
        _ = pricing_map["pricing_tier"]

    unique_seat_ids = list(dict.fromkeys(seat_ids))
    if not unique_seat_ids:
        raise InvalidBookingRequestError("At least one seat_id must be provided")

    show = db.scalar(select(Show).options(selectinload(Show.movie)).where(Show.id == show_id))
    if show is None:
        raise ShowNotFoundError(f"Show {show_id} not found")

    # Release expired holds before checking seat availability
    if not chaos_state.double_booking:
        release_expired_holds(db)

    seat_stmt = select(Seat).where(and_(Seat.show_id == show_id, Seat.id.in_(unique_seat_ids))).order_by(Seat.id)
    if not chaos_state.double_booking and db.get_bind().dialect.name == "postgresql":
        seat_stmt = seat_stmt.with_for_update()

    seats = db.scalars(seat_stmt).all()
    if len(seats) != len(unique_seat_ids):
        found = {s.id for s in seats}
        missing = [sid for sid in unique_seat_ids if sid not in found]
        raise SeatNotFoundError(f"Seat(s) {missing} not found for show {show_id}")

    if not chaos_state.double_booking:
        conflicts = db.scalars(
            select(Booking).where(
                and_(
                    Booking.show_id == show_id,
                    Booking.seat_id.in_(unique_seat_ids),
                    Booking.status.in_(("HELD", "PENDING", "CONFIRMED")),
                )
            )
        ).all()
        if conflicts:
            taken_ids = [c.seat_id for c in conflicts]
            raise SeatUnavailableError(f"Seat(s) {taken_ids} are already held or booked")

    now = datetime.now(timezone.utc)
    hold_expires = now + timedelta(minutes=settings.booking_hold_minutes)
    group_id = str(uuid.uuid4())
    booking_code = f"DT-{uuid.uuid4().hex[:6].upper()}"

    created_bookings: list[Booking] = []
    total_paise = 0

    for seat in seats:
        # Stale price bug silently charges outdated flat ₹100 instead of seat tier price
        seat_price = 10000 if chaos_state.stale_price_bug else seat.price_paise
        total_paise += seat_price
        booking = Booking(
            id=str(uuid.uuid4()),
            booking_code=booking_code,
            group_id=group_id,
            show_id=show_id,
            seat_id=seat.id,
            customer_name=customer_name,
            customer_email=customer_email,
            customer_phone=customer_phone,
            status="HELD",
            amount_paise=seat_price,
            razorpay_order_id=None,
            hold_expires_at=hold_expires,
        )
        db.add(booking)
        created_bookings.append(booking)

    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise SeatUnavailableError("One or more selected seats are no longer available") from exc

    primary = created_bookings[0]
    set_booking_context(booking_id=primary.id)
    _record_booking_status("HELD")

    if hold_only:
        db.commit()
        return _serialize_booking_group(db, created_bookings)

    try:
        order = razorpay_service.create_order(
            amount_paise=total_paise,
            receipt=booking_code,
            notes={"booking_code": booking_code, "show_id": str(show_id)},
        )
    except Exception:
        db.rollback()
        raise

    order_id = order["id"]
    for b in created_bookings:
        b.razorpay_order_id = order_id
        b.status = "PENDING"
        _record_booking_status("PENDING")

    payment = Payment(
        id=str(uuid.uuid4()),
        booking_id=primary.id,
        razorpay_order_id=order_id,
        amount_paise=total_paise,
        currency="INR",
        status="CREATED",
    )
    db.add(payment)
    db.commit()

    logger.info(
        "Booking created and payment order initialized",
        extra={
            "booking_id": primary.id,
            "booking_code": booking_code,
            "amount_paise": total_paise,
        },
    )
    return _serialize_booking_group(db, created_bookings)


def get_booking(db: Session, booking_identifier: str) -> dict[str, Any]:
    release_expired_holds(db)
    target = db.scalar(
        select(Booking).where(
            (Booking.id == booking_identifier) | (Booking.booking_code == booking_identifier)
        )
    )
    if target is None:
        raise BookingNotFoundError(f"Booking '{booking_identifier}' not found")

    group_bookings = db.scalars(
        select(Booking).where(Booking.group_id == target.group_id).order_by(Booking.created_at)
    ).all()
    set_booking_context(booking_id=target.id)
    return _serialize_booking_group(db, group_bookings)


def verify_and_confirm_payment(
    db: Session,
    *,
    razorpay_order_id: str,
    razorpay_payment_id: str,
    razorpay_signature: str,
) -> dict[str, Any]:
    bookings = db.scalars(
        select(Booking).where(Booking.razorpay_order_id == razorpay_order_id).order_by(Booking.created_at)
    ).all()
    if not bookings:
        raise BookingNotFoundError(f"No booking found for order {razorpay_order_id}")

    primary = bookings[0]
    set_booking_context(booking_id=primary.id, payment_id=razorpay_payment_id)

    if not razorpay_service.verify_payment_signature(
        razorpay_order_id, razorpay_payment_id, razorpay_signature
    ):
        raise razorpay_service.RazorpaySignatureError("Invalid payment signature")

    payment = db.scalar(select(Payment).where(Payment.razorpay_order_id == razorpay_order_id))
    total_amount = sum(b.amount_paise for b in bookings)
    if payment is None:
        payment = Payment(
            id=str(uuid.uuid4()),
            booking_id=primary.id,
            razorpay_order_id=razorpay_order_id,
            razorpay_payment_id=razorpay_payment_id,
            razorpay_signature=razorpay_signature,
            amount_paise=total_amount,
            currency="INR",
            status="CAPTURED",
        )
        db.add(payment)
    else:
        payment.razorpay_payment_id = razorpay_payment_id
        payment.razorpay_signature = razorpay_signature
        payment.status = "CAPTURED"

    # Silent logic bug: paid_but_pending skips booking confirmation without logging any error
    if not chaos_state.paid_but_pending:
        for b in bookings:
            if b.status != "CONFIRMED":
                b.status = "CONFIRMED"
                _record_booking_status("CONFIRMED")

    db.commit()

    return {
        "verified": True,
        "booking_id": primary.id,
        "booking_code": primary.booking_code,
        "status": primary.status,
        "razorpay_order_id": razorpay_order_id,
        "razorpay_payment_id": razorpay_payment_id,
        "amount_paise": total_amount,
    }


def process_razorpay_webhook(
    db: Session,
    *,
    raw_body: bytes,
    signature: str,
    event_id: str | None,
    payload: dict[str, Any],
) -> dict[str, Any]:
    event_type = str(payload.get("event") or "unknown")
    resolved_event_id = (event_id or "").strip() or hashlib.sha256(raw_body).hexdigest()[:32]

    if not razorpay_service.verify_webhook_signature(raw_body, signature):
        _record_webhook_event(event_type, "invalid_signature")
        raise razorpay_service.RazorpaySignatureError("Invalid webhook signature")

    existing = db.scalar(select(WebhookEvent).where(WebhookEvent.event_id == resolved_event_id))
    if existing is not None:
        _record_webhook_event(event_type, "duplicate")
        return {
            "status": "duplicate",
            "event_id": resolved_event_id,
            "event_type": event_type,
            "idempotent": True,
        }

    entity = payload.get("payload", {}).get("payment", {}).get("entity", {})
    order_id = entity.get("order_id")
    payment_id = entity.get("id")
    amount_paise = int(entity.get("amount") or 0)

    if payment_id:
        set_booking_context(payment_id=str(payment_id))

    if event_type == "payment.captured" and order_id:
        bookings = db.scalars(select(Booking).where(Booking.razorpay_order_id == order_id)).all()
        primary = bookings[0] if bookings else None
        if primary is not None:
            set_booking_context(booking_id=primary.id, payment_id=str(payment_id or ""))

        payment = db.scalar(select(Payment).where(Payment.razorpay_order_id == order_id))
        if payment is None:
            payment = Payment(
                id=str(uuid.uuid4()),
                booking_id=primary.id if primary else None,
                razorpay_order_id=order_id,
                razorpay_payment_id=payment_id,
                amount_paise=amount_paise or (sum(b.amount_paise for b in bookings) if bookings else 0),
                currency="INR",
                status="CAPTURED",
            )
            db.add(payment)
        else:
            payment.razorpay_payment_id = payment_id or payment.razorpay_payment_id
            payment.status = "CAPTURED"
        db.commit()

        # Bad release regression: payment captured, then buggy v1.1.0 metadata parser crashes
        if runtime_config.bad_release_active or chaos_state.bad_release:
            _record_webhook_event(event_type, "error")
            release_tag = entity.get("release_metadata_v2")
            _ = release_tag.upper()  # Natural AttributeError: NoneType has no attribute 'upper'

        if not chaos_state.paid_but_pending:
            for b in bookings:
                if b.status != "CONFIRMED":
                    b.status = "CONFIRMED"
                    _record_booking_status("CONFIRMED")

        db.add(
            WebhookEvent(
                event_id=resolved_event_id,
                event_type=event_type,
                razorpay_order_id=order_id,
                razorpay_payment_id=payment_id,
                payload_masked=_mask_webhook_payload(payload),
                outcome="processed",
            )
        )
        db.commit()
        _record_webhook_event(event_type, "processed")
        return {
            "status": "processed",
            "event_id": resolved_event_id,
            "event_type": event_type,
            "idempotent": False,
        }

    if event_type == "payment.failed" and order_id:
        bookings = db.scalars(select(Booking).where(Booking.razorpay_order_id == order_id)).all()
        payment = db.scalar(select(Payment).where(Payment.razorpay_order_id == order_id))
        reason = entity.get("error_description") or "Payment failed"
        if payment is not None:
            payment.razorpay_payment_id = payment_id or payment.razorpay_payment_id
            payment.status = "FAILED"
            payment.failure_reason = str(reason)
        for b in bookings:
            if b.status in ("HELD", "PENDING"):
                b.status = "FAILED"
                _record_booking_status("FAILED")

        db.add(
            WebhookEvent(
                event_id=resolved_event_id,
                event_type=event_type,
                razorpay_order_id=order_id,
                razorpay_payment_id=payment_id,
                payload_masked=_mask_webhook_payload(payload),
                outcome="processed",
            )
        )
        db.commit()
        _record_webhook_event(event_type, "processed")
        return {
            "status": "processed",
            "event_id": resolved_event_id,
            "event_type": event_type,
            "idempotent": False,
        }

    db.add(
        WebhookEvent(
            event_id=resolved_event_id,
            event_type=event_type,
            razorpay_order_id=order_id,
            razorpay_payment_id=payment_id,
            payload_masked=_mask_webhook_payload(payload),
            outcome="ignored",
        )
    )
    db.commit()
    _record_webhook_event(event_type, "ignored")
    return {
        "status": "ignored",
        "event_id": resolved_event_id,
        "event_type": event_type,
        "idempotent": False,
    }


def record_failed_login(client_ip: str, email: str) -> None:
    if _login_metric_cb is not None:
        _login_metric_cb()
    logger.warning(f"Failed login attempt from {client_ip} for account {email}")
