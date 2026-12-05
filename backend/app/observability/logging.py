from __future__ import annotations

import json
import logging
import re
import sys
import threading
import traceback
from collections import deque
from datetime import datetime, timezone
from typing import Any

from app.config import runtime_config
from app.observability.context import (
    booking_id_var,
    endpoint_var,
    get_request_id,
    method_var,
    payment_id_var,
)

# Regex patterns for PII and secret redaction
_EMAIL_RE = re.compile(r"\b([A-Za-z0-9_.+-])([A-Za-z0-9_.+-]*)(@[A-Za-z0-9-]+\.[A-Za-z0-9-.]+)\b")
_PHONE_RE = re.compile(r"(?<!\d)(\+?91[\s-]?)?([6-9]\d{5})(\d{4})(?!\d)")
_CARD_RE = re.compile(r"\b(?:\d[ -]*?){13,19}\b")
_SECRET_TOKEN_RE = re.compile(
    r"(pt_live_[A-Za-z0-9_\-]+|rzp_live_[A-Za-z0-9_\-]+|Bearer\s+[A-Za-z0-9._\-]+)"
)
_KV_SECRET_RE = re.compile(
    r"(?i)(password|secret|api_key|webhook_secret|token)(\s*[=:]\s*)([^\s,;\"']+)"
)


def mask_pii(text: str | None) -> str:
    """Mask emails, phone numbers, card numbers, and secrets in log text."""
    if not text:
        return ""
    out = _SECRET_TOKEN_RE.sub("[REDACTED]", text)
    out = _KV_SECRET_RE.sub(r"\1\2[REDACTED]", out)
    out = _EMAIL_RE.sub(lambda m: f"{m.group(1)}***{m.group(3)}", out)
    out = _PHONE_RE.sub(lambda m: f"{m.group(1) or ''}******{m.group(3)}", out)
    out = _CARD_RE.sub("[CARD_REDACTED]", out)
    return out


class LogRingBuffer:
    def __init__(self, maxlen: int = 5000) -> None:
        self._lock = threading.RLock()
        self._entries: deque[dict[str, Any]] = deque(maxlen=maxlen)

    def append(self, entry: dict[str, Any]) -> None:
        with self._lock:
            self._entries.append(entry)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def query(
        self,
        *,
        level: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        endpoint: str | None = None,
        request_id: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._entries)

        results: list[dict[str, Any]] = []
        for entry in reversed(items):
            if level and entry.get("level", "").upper() != level.upper():
                continue
            if endpoint and entry.get("endpoint") != endpoint:
                continue
            if request_id and entry.get("request_id") != request_id:
                continue
            if since is not None or until is not None:
                entry_ts = datetime.fromisoformat(entry["ts"])
                if since is not None and entry_ts < since:
                    continue
                if until is not None and entry_ts > until:
                    continue
            results.append(entry)
            if len(results) >= limit:
                break
        return results


log_ring_buffer = LogRingBuffer(maxlen=5000)


class StructuredJsonHandler(logging.Handler):
    """Writes structured masked JSON logs to the 5000-entry ring buffer and stdout."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            ts = datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat()
            raw_message = record.getMessage()
            masked_message = mask_pii(raw_message)

            stack_str: str | None = None
            error_type: str | None = getattr(record, "error_type", None)
            error_msg: str | None = getattr(record, "error", None)

            if record.exc_info and record.exc_info[0] is not None:
                exc_type, exc_val, _ = record.exc_info
                error_type = error_type or exc_type.__name__
                error_msg = error_msg or mask_pii(str(exc_val))
                stack_str = mask_pii("".join(traceback.format_exception(*record.exc_info)))
            elif error_msg:
                error_msg = mask_pii(str(error_msg))

            entry = {
                "ts": ts,
                "level": record.levelname,
                "logger": record.name,
                "message": masked_message,
                "request_id": getattr(record, "request_id", None) or get_request_id() or None,
                "endpoint": getattr(record, "endpoint", None) or endpoint_var.get() or None,
                "method": getattr(record, "method", None) or method_var.get() or None,
                "status": getattr(record, "status", None),
                "duration_ms": getattr(record, "duration_ms", None),
                "error_type": error_type,
                "error": error_msg,
                "stack": stack_str,
                "booking_id": getattr(record, "booking_id", None) or booking_id_var.get() or None,
                "payment_id": getattr(record, "payment_id", None) or payment_id_var.get() or None,
                "version": runtime_config.app_version,
            }

            log_ring_buffer.append(entry)
            sys.stdout.write(json.dumps(entry, default=str) + "\n")
            sys.stdout.flush()
        except Exception:
            self.handleError(record)


_configured = False
_config_lock = threading.Lock()


def configure_structured_logging() -> None:
    global _configured
    with _config_lock:
        root = logging.getLogger("dont_trust")
        root.setLevel(logging.INFO)
        root.disabled = False
        root.propagate = False
        for name, lgr in list(logging.Logger.manager.loggerDict.items()):
            if name.startswith("dont_trust") and isinstance(lgr, logging.Logger):
                lgr.disabled = False
        if not any(isinstance(h, StructuredJsonHandler) for h in root.handlers):
            root.handlers.clear()
            root.addHandler(StructuredJsonHandler())
        _configured = True
