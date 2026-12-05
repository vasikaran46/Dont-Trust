from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import runtime_config
from app.db.models import ConfigHistory, Movie, Seat, Show
from app.db.session import get_session_factory

TAMIL_MOVIES: list[dict] = [
    {
        "title": "Amaran",
        "slug": "amaran",
        "language": "Tamil",
        "genre": "Action / Biography",
        "duration_mins": 169,
        "certificate": "UA",
        "rating": 8.6,
        "release_year": 2024,
        "synopsis": (
            "Chronicles the extraordinary courage and personal sacrifice of Major Mukund "
            "Varadarajan during a high-stakes counter-insurgency mission in Kashmir."
        ),
        "poster_url": "https://placehold.co/480x720/14121d/f59e0b?text=AMARAN",
        "backdrop_url": "https://placehold.co/1280x640/14121d/f59e0b?text=AMARAN+IMAX",
        "accent_color": "#f59e0b",
        "base_price_paise": 18000,
        "theater": "Sathyam Cinemas, Royapettah",
    },
    {
        "title": "Maharaja",
        "slug": "maharaja",
        "language": "Tamil",
        "genre": "Thriller / Drama",
        "duration_mins": 141,
        "certificate": "UA",
        "rating": 8.7,
        "release_year": 2024,
        "synopsis": (
            "A soft-spoken barber reports the theft of an iron dustbin named Lakshmi, "
            "triggering a razor-sharp web of revenge and hidden truths."
        ),
        "poster_url": "https://placehold.co/480x720/17111a/ef4444?text=MAHARAJA",
        "backdrop_url": "https://placehold.co/1280x640/17111a/ef4444?text=MAHARAJA",
        "accent_color": "#ef4444",
        "base_price_paise": 17000,
        "theater": "Escape Cinemas, Express Avenue",
    },
    {
        "title": "Lubber Pandhu",
        "slug": "lubber-pandhu",
        "language": "Tamil",
        "genre": "Sports / Drama",
        "duration_mins": 146,
        "certificate": "U",
        "rating": 8.5,
        "release_year": 2024,
        "synopsis": (
            "Two fiercely competitive street-cricket icons clash over ego, pride, and "
            "family ties across unforgettable village tournaments."
        ),
        "poster_url": "https://placehold.co/480x720/0d1b1e/10b981?text=LUBBER+PANDHU",
        "backdrop_url": "https://placehold.co/1280x640/0d1b1e/10b981?text=LUBBER+PANDHU",
        "accent_color": "#10b981",
        "base_price_paise": 15000,
        "theater": "Palazzo, Forum Vijaya Mall",
    },
    {
        "title": "Leo",
        "slug": "leo",
        "language": "Tamil",
        "genre": "Action / Crime",
        "duration_mins": 164,
        "certificate": "UA",
        "rating": 7.9,
        "release_year": 2023,
        "synopsis": (
            "A mild-mannered cafe owner in Himachal Pradesh finds his quiet life shattered "
            "when ruthless cartel syndicates claim he belongs to their bloody past."
        ),
        "poster_url": "https://placehold.co/480x720/1a1014/f97316?text=LEO",
        "backdrop_url": "https://placehold.co/1280x640/1a1014/f97316?text=LEO+LCU",
        "accent_color": "#f97316",
        "base_price_paise": 20000,
        "theater": "PVR IMAX, Velachery Phoenix",
    },
    {
        "title": "Jailer",
        "slug": "jailer",
        "language": "Tamil",
        "genre": "Action / Dark Comedy",
        "duration_mins": 168,
        "certificate": "UA",
        "rating": 8.1,
        "release_year": 2023,
        "synopsis": (
            "A retired prison warden launches a relentless one-man crusade across borders "
            "to rescue his missing police-officer son from an antiquities syndicate."
        ),
        "poster_url": "https://placehold.co/480x720/101424/eab308?text=JAILER",
        "backdrop_url": "https://placehold.co/1280x640/101424/eab308?text=JAILER",
        "accent_color": "#eab308",
        "base_price_paise": 19000,
        "theater": "AGS Cinemas, T. Nagar",
    },
]

SHOW_OFFSETS_HOURS = [
    (0, 10, 30, "Screen 1 - Atmos"),
    (0, 14, 45, "Screen 2 - Laser"),
    (0, 19, 30, "Screen 3 - IMAX"),
]

SEAT_ROWS = [
    ("A", "CLASSIC", 15000),
    ("B", "CLASSIC", 15000),
    ("C", "PRIME", 22000),
    ("D", "PRIME", 22000),
    ("E", "VIP", 32000),
]


def _build_50_seats(show_id: int) -> list[Seat]:
    seats: list[Seat] = []
    for row_label, tier, price_paise in SEAT_ROWS:
        for num in range(1, 11):
            seats.append(
                Seat(
                    show_id=show_id,
                    row_label=row_label,
                    seat_number=num,
                    seat_code=f"{row_label}{num}",
                    tier=tier,
                    price_paise=price_paise,
                )
            )
    return seats


def seed_database(db: Session) -> dict[str, int]:
    """Idempotently seed 5 recent Tamil movies, 3 shows each (15), and 50 seats per show (750)."""
    now = datetime.now(timezone.utc)
    base_day = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)

    movies_created = 0
    shows_created = 0
    seats_created = 0

    for m_data in TAMIL_MOVIES:
        movie = db.scalar(select(Movie).where(Movie.slug == m_data["slug"]))
        if movie is None:
            movie = Movie(
                title=m_data["title"],
                slug=m_data["slug"],
                language=m_data["language"],
                genre=m_data["genre"],
                duration_mins=m_data["duration_mins"],
                certificate=m_data["certificate"],
                rating=m_data["rating"],
                release_year=m_data["release_year"],
                synopsis=m_data["synopsis"],
                poster_url=m_data["poster_url"],
                backdrop_url=m_data["backdrop_url"],
                accent_color=m_data["accent_color"],
            )
            db.add(movie)
            db.flush()
            movies_created += 1

        existing_shows = db.scalar(select(func.count(Show.id)).where(Show.movie_id == movie.id)) or 0
        if existing_shows == 0:
            for day_offset, hour, minute, screen in SHOW_OFFSETS_HOURS:
                show_dt = base_day + timedelta(days=day_offset, hours=hour, minutes=minute)
                show = Show(
                    movie_id=movie.id,
                    theater_name=m_data["theater"],
                    screen_name=screen,
                    show_time=show_dt,
                    base_price_paise=m_data["base_price_paise"],
                    total_seats=50,
                )
                db.add(show)
                db.flush()
                shows_created += 1

                seat_objs = _build_50_seats(show.id)
                db.add_all(seat_objs)
                seats_created += len(seat_objs)

    baseline_exists = db.scalar(
        select(func.count(ConfigHistory.id)).where(ConfigHistory.is_good_baseline.is_(True))
    ) or 0
    if baseline_exists == 0:
        db.add(
            ConfigHistory(
                config_key="initial_baseline",
                config_snapshot_safe=json.dumps(runtime_config.export_safe_snapshot()),
                previous_snapshot_safe=None,
                changed_by="seed",
                is_good_baseline=True,
            )
        )

    db.commit()

    total_movies = db.scalar(select(func.count(Movie.id))) or 0
    total_shows = db.scalar(select(func.count(Show.id))) or 0
    total_seats = db.scalar(select(func.count(Seat.id))) or 0

    return {
        "movies_created": movies_created,
        "shows_created": shows_created,
        "seats_created": seats_created,
        "total_movies": int(total_movies),
        "total_shows": int(total_shows),
        "total_seats": int(total_seats),
    }


def main() -> None:
    factory = get_session_factory()
    with factory() as db:
        summary = seed_database(db)
    print(f"Seed complete: {summary}")


if __name__ == "__main__":
    main()
