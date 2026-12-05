from __future__ import annotations

from datetime import datetime
from pydantic import BaseModel, Field


class ShowSummaryOut(BaseModel):
    id: int
    movie_id: int
    theater_name: str
    screen_name: str
    show_time: datetime
    base_price_paise: int
    total_seats: int
    available_seats: int


class MovieOut(BaseModel):
    id: int
    title: str
    slug: str
    language: str
    genre: str
    duration_mins: int
    certificate: str
    rating: float
    release_year: int
    synopsis: str
    poster_url: str | None = None
    backdrop_url: str | None = None
    accent_color: str | None = None
    shows: list[ShowSummaryOut] = Field(default_factory=list)


class SeatOut(BaseModel):
    id: int
    show_id: int
    row_label: str
    seat_number: int
    seat_code: str
    tier: str
    price_paise: int
    status: str  # AVAILABLE, HELD, PENDING, CONFIRMED
    hold_expires_at: datetime | None = None


class ShowSeatsOut(BaseModel):
    show: ShowSummaryOut
    movie_title: str
    movie_slug: str
    seats: list[SeatOut]
    available_count: int
    held_count: int
    booked_count: int


class CreateBookingRequest(BaseModel):
    show_id: int
    seat_ids: list[int] | None = None
    seat_id: int | None = None
    customer_name: str = Field(min_length=1, max_length=120)
    customer_email: str = Field(min_length=3, max_length=255)
    customer_phone: str = Field(min_length=6, max_length=32)
    hold_only: bool = False


class BookingSeatDetail(BaseModel):
    booking_id: str
    seat_id: int
    seat_code: str
    tier: str
    price_paise: int
    status: str


class BookingOut(BaseModel):
    id: str
    booking_code: str
    group_id: str
    show_id: int
    movie_title: str
    theater_name: str
    screen_name: str
    show_time: datetime
    status: str
    amount_paise: int
    currency: str = "INR"
    razorpay_order_id: str | None = None
    razorpay_key_id: str | None = None
    hold_expires_at: datetime
    seats: list[BookingSeatDetail] = Field(default_factory=list)
    created_at: datetime


class PaymentVerifyRequest(BaseModel):
    razorpay_order_id: str
    razorpay_payment_id: str
    razorpay_signature: str


class PaymentVerifyResponse(BaseModel):
    verified: bool
    booking_id: str
    booking_code: str
    status: str
    razorpay_order_id: str
    razorpay_payment_id: str
    amount_paise: int


class WebhookAckResponse(BaseModel):
    status: str
    event_id: str
    event_type: str
    idempotent: bool = False


class LoginRequest(BaseModel):
    email: str
    password: str
