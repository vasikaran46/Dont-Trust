from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.db.session import get_db, get_session_factory
from app.schemas.booking import (
    BookingOut,
    CreateBookingRequest,
    LoginRequest,
    MovieOut,
    PaymentVerifyRequest,
    PaymentVerifyResponse,
    ShowSeatsOut,
    WebhookAckResponse,
)
from app.services import booking_service, razorpay_service
from app.services.chaos_state import chaos_state

router = APIRouter(tags=["business"])


@router.get("/movies", response_model=list[MovieOut])
def get_movies(
    language: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> list[dict]:
    return booking_service.list_movies(db, language=language)


@router.get("/shows/{show_id}/seats", response_model=ShowSeatsOut)
async def get_show_seats(show_id: int) -> dict:
    # Hang cleanly in async mode without blocking /health, /metrics, or /chaos/reset
    if chaos_state.infinite_loop_hang:
        elapsed = 0.0
        step = 0.1
        limit = chaos_state.hang_seconds
        while chaos_state.infinite_loop_hang and elapsed < limit:
            await asyncio.sleep(step)
            elapsed += step
        if chaos_state.infinite_loop_hang:
            raise HTTPException(
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                detail="Request timed out while querying seat inventory",
            )

    def _load() -> dict:
        factory = get_session_factory()
        with factory() as db:
            return booking_service.get_show_seats(db, show_id)

    try:
        return await run_in_threadpool(_load)
    except booking_service.ShowNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/bookings", response_model=BookingOut, status_code=status.HTTP_201_CREATED)
def create_booking(
    payload: CreateBookingRequest,
    db: Session = Depends(get_db),
) -> dict:
    seat_ids = list(payload.seat_ids or [])
    if payload.seat_id is not None and payload.seat_id not in seat_ids:
        seat_ids.append(payload.seat_id)

    try:
        return booking_service.create_booking(
            db,
            show_id=payload.show_id,
            seat_ids=seat_ids,
            customer_name=payload.customer_name,
            customer_email=payload.customer_email,
            customer_phone=payload.customer_phone,
            hold_only=payload.hold_only,
        )
    except booking_service.InvalidBookingRequestError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    except (booking_service.ShowNotFoundError, booking_service.SeatNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except booking_service.SeatUnavailableError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except razorpay_service.RazorpayCircuitOpenError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except razorpay_service.RazorpayTimeoutError as exc:
        raise HTTPException(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail=str(exc)) from exc
    except razorpay_service.RazorpayError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc


@router.get("/bookings/{booking_id}", response_model=BookingOut)
def get_booking(
    booking_id: str,
    db: Session = Depends(get_db),
) -> dict:
    try:
        return booking_service.get_booking(db, booking_id)
    except booking_service.BookingNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/payments/verify", response_model=PaymentVerifyResponse)
def verify_payment(
    payload: PaymentVerifyRequest,
    db: Session = Depends(get_db),
) -> dict:
    try:
        return booking_service.verify_and_confirm_payment(
            db,
            razorpay_order_id=payload.razorpay_order_id,
            razorpay_payment_id=payload.razorpay_payment_id,
            razorpay_signature=payload.razorpay_signature,
        )
    except booking_service.BookingNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except razorpay_service.RazorpaySignatureError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/webhooks/razorpay", response_model=WebhookAckResponse)
async def razorpay_webhook(
    request: Request,
    x_razorpay_signature: str = Header(default=""),
    x_razorpay_event_id: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> dict:
    raw_body = await request.body()
    try:
        payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Malformed webhook JSON") from exc

    try:
        return booking_service.process_razorpay_webhook(
            db,
            raw_body=raw_body,
            signature=x_razorpay_signature,
            event_id=x_razorpay_event_id,
            payload=payload,
        )
    except razorpay_service.RazorpaySignatureError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/auth/login")
def login(payload: LoginRequest, request: Request) -> dict:
    client_ip = request.client.host if request.client else "unknown"
    # Lightweight auth check for observability & login_burst scenario
    if payload.email == "demo@donttrust.app" and payload.password == "demo1234":
        return {"authenticated": True, "user": payload.email}
    booking_service.record_failed_login(client_ip, payload.email)
    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")
