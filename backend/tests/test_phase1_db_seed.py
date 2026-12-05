from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, inspect, select
from sqlalchemy.exc import IntegrityError

from app.config import normalize_database_url
from app.db.models import Booking, ConfigHistory, Movie, Seat, Show
from app.db.seed import seed_database


def test_normalize_database_url_escapes_special_password_chars() -> None:
    raw = "postgresql://postgres:pass@word#321@db.example.supabase.co:5432/postgres"
    normalized = normalize_database_url(raw)
    assert normalized == "postgresql+psycopg://postgres:pass%40word%23321@db.example.supabase.co:5432/postgres"


def test_alembic_tables_and_seed_counts(isolated_db) -> None:
    factory = isolated_db
    with factory() as db:
        inspector = inspect(db.get_bind())
        tables = set(inspector.get_table_names())
        expected = {
            "movies",
            "shows",
            "seats",
            "bookings",
            "payments",
            "webhook_events",
            "app_events",
            "config_history",
        }
        assert expected.issubset(tables)

        assert db.scalar(select(func.count(Movie.id))) == 5
        assert db.scalar(select(func.count(Show.id))) == 15
        assert db.scalar(select(func.count(Seat.id))) == 750
        assert db.scalar(select(func.count(ConfigHistory.id))) >= 1

        # Re-running seed must be idempotent
        summary = seed_database(db)
        assert summary["movies_created"] == 0
        assert summary["shows_created"] == 0
        assert summary["seats_created"] == 0
        assert summary["total_movies"] == 5
        assert summary["total_shows"] == 15
        assert summary["total_seats"] == 750


def test_active_booking_unique_constraint(isolated_db) -> None:
    factory = isolated_db
    now = datetime.now(timezone.utc)

    with factory() as db:
        show = db.scalar(select(Show).limit(1))
        assert show is not None
        seat = db.scalar(select(Seat).where(Seat.show_id == show.id).limit(1))
        assert seat is not None

        b1 = Booking(
            booking_code="DT-TEST01",
            group_id="grp-1",
            show_id=show.id,
            seat_id=seat.id,
            customer_name="Arjun",
            customer_email="arjun@example.com",
            customer_phone="+919876543210",
            status="HELD",
            amount_paise=seat.price_paise,
            hold_expires_at=now + timedelta(minutes=5),
        )
        db.add(b1)
        db.commit()

        # Second active booking for same (show_id, seat_id) must fail
        b2 = Booking(
            booking_code="DT-TEST02",
            group_id="grp-2",
            show_id=show.id,
            seat_id=seat.id,
            customer_name="Karthik",
            customer_email="karthik@example.com",
            customer_phone="+919876543211",
            status="PENDING",
            amount_paise=seat.price_paise,
            hold_expires_at=now + timedelta(minutes=5),
        )
        db.add(b2)
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        # Once expired, the same seat can be booked again cleanly
        b1.status = "EXPIRED"
        db.commit()

        b3 = Booking(
            booking_code="DT-TEST03",
            group_id="grp-3",
            show_id=show.id,
            seat_id=seat.id,
            customer_name="Priya",
            customer_email="priya@example.com",
            customer_phone="+919876543212",
            status="CONFIRMED",
            amount_paise=seat.price_paise,
            hold_expires_at=now + timedelta(minutes=5),
        )
        db.add(b3)
        db.commit()
