from __future__ import annotations

import contextvars
import uuid

request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="")
booking_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("booking_id", default="")
payment_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("payment_id", default="")
endpoint_var: contextvars.ContextVar[str] = contextvars.ContextVar("endpoint", default="")
method_var: contextvars.ContextVar[str] = contextvars.ContextVar("method", default="")


def ensure_request_id(incoming: str | None = None) -> str:
    rid = (incoming or "").strip() or str(uuid.uuid4())
    request_id_var.set(rid)
    return rid


def get_request_id() -> str:
    return request_id_var.get() or ""


def set_booking_context(booking_id: str | None = None, payment_id: str | None = None) -> None:
    if booking_id is not None:
        booking_id_var.set(booking_id)
    if payment_id is not None:
        payment_id_var.set(payment_id)


def clear_request_context() -> None:
    request_id_var.set("")
    booking_id_var.set("")
    payment_id_var.set("")
    endpoint_var.set("")
    method_var.set("")
