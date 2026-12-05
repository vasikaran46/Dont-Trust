from __future__ import annotations

import hashlib
import hmac
import logging
import os
import threading
import time
import uuid
from collections.abc import Callable
from typing import Any

import httpx

from app.config import runtime_config, validate_razorpay_test_mode
from app.observability.context import get_request_id
from app.services.chaos_state import chaos_state

logger = logging.getLogger("dont_trust.razorpay")

# Optional metric callbacks wired in Phase 3
_razorpay_metric_cb: Callable[[str, float, bool], None] | None = None


def set_razorpay_metric_callback(cb: Callable[[str, float, bool], None] | None) -> None:
    global _razorpay_metric_cb
    _razorpay_metric_cb = cb


def _emit_metric(outcome: str, duration_s: float, is_up: bool) -> None:
    if _razorpay_metric_cb is not None:
        _razorpay_metric_cb(outcome, duration_s, is_up)


class RazorpayError(Exception):
    """Base Razorpay integration error."""


class RazorpayTimeoutError(RazorpayError):
    """Upstream Razorpay timeout or 5xx error."""


class RazorpayCircuitOpenError(RazorpayError):
    """Circuit breaker open due to consecutive upstream errors."""


class RazorpaySignatureError(RazorpayError):
    """Invalid Razorpay HMAC signature."""


class RazorpayCircuitBreaker:
    """Simple thread-safe circuit breaker for Razorpay upstream calls."""

    def __init__(self, failure_threshold: int = 3, recovery_timeout: float = 15.0) -> None:
        self._lock = threading.RLock()
        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self.state = "closed"  # closed | open | half_open
        self.failure_count = 0
        self.opened_at = 0.0

    def allow_request(self) -> bool:
        with self._lock:
            if self.state == "closed":
                return True
            if self.state == "open":
                if (time.monotonic() - self.opened_at) >= self.recovery_timeout:
                    self.state = "half_open"
                    return True
                return False
            return True

    def record_success(self) -> None:
        with self._lock:
            self.failure_count = 0
            self.state = "closed"

    def record_failure(self) -> None:
        with self._lock:
            self.failure_count += 1
            if self.failure_count >= self.failure_threshold or self.state == "half_open":
                self.state = "open"
                self.opened_at = time.monotonic()

    def reset(self) -> None:
        with self._lock:
            self.state = "closed"
            self.failure_count = 0
            self.opened_at = 0.0

    def status_dict(self) -> dict[str, Any]:
        with self._lock:
            return {
                "state": self.state,
                "failure_count": self.failure_count,
                "failure_threshold": self.failure_threshold,
                "recovery_timeout": self.recovery_timeout,
            }


circuit_breaker = RazorpayCircuitBreaker()


def _is_placeholder_key(key_id: str, key_secret: str) -> bool:
    if not key_id or not key_secret:
        return True
    placeholders = ("placeholder", "unit_test", "unit_key", "your_key", "demo")
    return any(p in key_id.lower() for p in placeholders) or any(
        p in key_secret.lower() for p in placeholders
    )


def compute_payment_signature(order_id: str, payment_id: str, secret: str | None = None) -> str:
    sec = secret if secret is not None else runtime_config.get_env_value("RAZORPAY_KEY_SECRET")
    message = f"{order_id}|{payment_id}".encode("utf-8")
    return hmac.new(sec.encode("utf-8"), message, hashlib.sha256).hexdigest()


def compute_webhook_signature(raw_body: bytes, secret: str | None = None) -> str:
    sec = secret if secret is not None else runtime_config.get_env_value("RAZORPAY_WEBHOOK_SECRET")
    return hmac.new(sec.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()


def verify_payment_signature(order_id: str, payment_id: str, signature: str) -> bool:
    secret = runtime_config.get_env_value("RAZORPAY_KEY_SECRET")
    if not secret:
        _emit_metric("config_error", 0.0, False)
        return False
    expected = compute_payment_signature(order_id, payment_id, secret)
    valid = hmac.compare_digest(expected, signature or "")
    _emit_metric("success" if valid else "signature_error", 0.001, True)
    return valid


def verify_webhook_signature(raw_body: bytes, signature: str) -> bool:
    secret = runtime_config.get_env_value("RAZORPAY_WEBHOOK_SECRET")
    if not secret:
        return False
    expected = compute_webhook_signature(raw_body, secret)
    return hmac.compare_digest(expected, signature or "")


def create_order(
    *,
    amount_paise: int,
    receipt: str,
    notes: dict[str, str] | None = None,
) -> dict[str, Any]:
    key_id = runtime_config.get_env_value("RAZORPAY_KEY_ID")
    key_secret = runtime_config.get_env_value("RAZORPAY_KEY_SECRET")
    validate_razorpay_test_mode(key_id)

    if not key_id or not key_secret:
        _emit_metric("config_error", 0.0, False)
        raise RazorpayError("Missing Razorpay credentials in configuration")

    cb_enabled = runtime_config.razorpay_circuit_breaker_enabled
    if cb_enabled and not circuit_breaker.allow_request():
        _emit_metric("circuit_open", 0.0, False)
        raise RazorpayCircuitOpenError(
            "Payment gateway circuit breaker is open; please retry shortly"
        )

    attempts = 3 if cb_enabled else 1
    last_exc: Exception | None = None

    for attempt in range(1, attempts + 1):
        started = time.perf_counter()
        try:
            if chaos_state.razorpay_timeout:
                raise RazorpayTimeoutError(
                    f"Upstream payment gateway read timeout after {runtime_config.razorpay_timeout_seconds:.1f}s (504 Gateway Timeout)"
                )

            offline_sim = os.environ.get("RAZORPAY_OFFLINE_SIMULATION", "false").lower() == "true"
            if offline_sim or _is_placeholder_key(key_id, key_secret):
                order = {
                    "id": f"order_{uuid.uuid4().hex[:14]}",
                    "entity": "order",
                    "amount": amount_paise,
                    "currency": "INR",
                    "receipt": receipt,
                    "status": "created",
                    "notes": notes or {},
                    "simulated": True,
                }
            else:
                headers = {}
                rid = get_request_id()
                if rid:
                    headers["X-Request-ID"] = rid
                resp = httpx.post(
                    "https://api.razorpay.com/v1/orders",
                    auth=(key_id, key_secret),
                    headers=headers,
                    json={
                        "amount": amount_paise,
                        "currency": "INR",
                        "receipt": receipt,
                        "notes": notes or {},
                    },
                    timeout=runtime_config.razorpay_timeout_seconds,
                )
                if resp.status_code >= 500:
                    raise RazorpayTimeoutError(
                        f"Upstream payment gateway returned HTTP {resp.status_code}"
                    )
                if resp.status_code >= 400:
                    raise RazorpayError(
                        f"Payment gateway rejected order request (HTTP {resp.status_code})"
                    )
                order = resp.json()

            elapsed = time.perf_counter() - started
            circuit_breaker.record_success()
            _emit_metric("success", elapsed, True)
            logger.info(
                "Razorpay order created",
                extra={"order_id": order.get("id"), "amount_paise": amount_paise},
            )
            return order

        except RazorpayTimeoutError as exc:
            elapsed = time.perf_counter() - started
            last_exc = exc
            circuit_breaker.record_failure()
            _emit_metric("timeout", elapsed, False)
            logger.warning(
                f"Razorpay gateway attempt {attempt}/{attempts} failed: {exc}"
            )
            if attempt < attempts:
                time.sleep(0.05 * attempt)
        except Exception as exc:
            elapsed = time.perf_counter() - started
            last_exc = exc
            circuit_breaker.record_failure()
            _emit_metric("error", elapsed, False)
            logger.error(f"Razorpay order creation error: {exc}")
            break

    assert last_exc is not None
    raise last_exc


def check_razorpay_health() -> tuple[bool, float, str]:
    start = time.perf_counter()
    if chaos_state.razorpay_timeout:
        return False, round((time.perf_counter() - start) * 1000, 2), "upstream request timed out (504)"

    key_id = runtime_config.get_env_value("RAZORPAY_KEY_ID")
    key_secret = runtime_config.get_env_value("RAZORPAY_KEY_SECRET")
    if not key_id or not key_secret:
        return False, round((time.perf_counter() - start) * 1000, 2), "missing Razorpay test keys"
    if not key_id.startswith("rzp_test_"):
        return False, round((time.perf_counter() - start) * 1000, 2), "invalid Razorpay key prefix (expected rzp_test_)"
    if circuit_breaker.state == "open":
        return False, round((time.perf_counter() - start) * 1000, 2), "circuit breaker open"

    latency_ms = round((time.perf_counter() - start) * 1000, 2)
    return True, latency_ms, "test-mode config valid"
