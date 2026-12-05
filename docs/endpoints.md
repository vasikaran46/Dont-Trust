# dont trust — API & Observability Endpoint Contracts

## 1. Observability Endpoints (Public Sentinel Contract)

### `GET /health`
Returns dependency and resource checks. Returns **HTTP 200** when `healthy` or `degraded`, and **HTTP 503** when any check reports `unhealthy`.

```json
{
  "status": "healthy | degraded | unhealthy",
  "version": "1.0.0",
  "git_sha": "dev-local",
  "deployed_at": "2026-12-05T12:00:00+00:00",
  "uptime_seconds": 142.5,
  "checks": {
    "database": { "status": "healthy", "latency_ms": 1.2, "detail": "connected" },
    "razorpay": { "status": "healthy", "latency_ms": 0.1, "detail": "test-mode config valid" },
    "llm_api": { "status": "healthy", "latency_ms": 0.05, "detail": "endpoint configured (qwen3.5-397b)" },
    "config": { "status": "healthy", "latency_ms": 0.04, "detail": "all required configuration keys present" },
    "disk": { "status": "healthy", "latency_ms": 0.1, "detail": "disk usage 42.1%" },
    "memory": { "status": "healthy", "latency_ms": 0.15, "detail": "process RSS 74.2 MB" }
  }
}
```

### `GET /metrics`
Prometheus text exposition format (`text/plain; version=0.0.4`). Accepts optional `Authorization: Bearer <METRICS_BEARER_TOKEN>` (enforced if `REQUIRE_METRICS_AUTH=true`).

Exported metrics:
- `http_requests_total{method,endpoint,status}`
- `http_request_duration_seconds_bucket{endpoint,le}`
- `app_errors_total{endpoint,error_type}`
- `process_resident_memory_bytes`, `process_cpu_seconds_total`
- `app_restarts_total`, `app_start_time_seconds`
- `db_pool_in_use`, `db_pool_size`, `db_query_duration_seconds`, `db_up`
- `razorpay_requests_total{outcome}`, `razorpay_latency_seconds`, `razorpay_up`
- `llm_requests_total{outcome}`, `llm_latency_seconds`
- `webhook_events_total{event,outcome}`
- `bookings_total{status}`
- `invariant_paid_but_pending_bookings`, `invariant_duplicate_seat_bookings`, `invariant_orphan_payments`, `invariant_expired_holds_not_released`
- `app_info{version,git_sha}`
- `failed_logins_total`, `queue_depth`

### `GET /logs`
Query parameters: `level`, `since` (ISO-8601), `until` (ISO-8601), `endpoint`, `request_id`, `limit` (`1..5000`, default `100`).
Returns entries from the 5,000-entry structured JSON ring buffer (PII & secrets masked):
- Fields: `ts`, `level`, `logger`, `message`, `request_id`, `endpoint`, `method`, `status`, `duration_ms`, `error_type`, `error`, `stack`, `booking_id`, `payment_id`, `version`.

### `GET /recent` and `GET /logs/recent`
Query parameter: `limit` (`1..500`, default `50`).
Returns a unified descending timeline (`items`) plus separate `requests` and `events` arrays. Persisted `app_events` types include `deploy`, `config_changed`, `chaos_injected`, `chaos_reset`, `restart`, `dependency_state_change`, and `reconcile`.

---

## 2. Chaos Engineering Endpoints (`CHAOS_ENABLED=true`)
- `GET /chaos/status`: Lists active scenarios, all 19 available scenario names, and category mapping.
- `POST /chaos/{scenario}`: Activates a failure scenario with optional JSON parameter overrides; records `chaos_injected` event in `/recent`.
- `POST /chaos/reset`: Reverts all active failure scenarios, releases leaked DB pool connections/memory buffers, restores `uq_active_booking_show_seat`, reconciles stuck chaos bookings, and logs `chaos_reset`.

---

## 3. Business & AI Agent API
- `GET /movies` (`?language=Tamil`) — List seeded movies and showtimes with live `available_seats`.
- `GET /shows/{id}/seats` — Return 50-seat grid (`A1`–`E10`), pricing tiers (`CLASSIC`/`PRIME`/`VIP`), and live status.
- `POST /bookings` — Hold seats (5-minute TTL) and create a Razorpay test-mode order (`PENDING`).
- `GET /bookings/{id}` — Retrieve booking status and ticket details by UUID or `booking_code`.
- `POST /payments/verify` — Verify Razorpay HMAC-SHA256 payment signature and transition booking to `CONFIRMED`.
- `POST /webhooks/razorpay` — Idempotent webhook handler for `payment.captured` and `payment.failed` (`X-Razorpay-Signature`, `X-Razorpay-Event-Id`).
- `POST /agent/book` — Natural-language ticket booking powered by Adaption Labs tool calling over `booking_service`.
- `POST /auth/login` — Lightweight demo auth endpoint emitting `failed_logins_total` telemetry.

---

## 4. Sentinel Remediation & AI Agent Recovery Endpoints

### `POST /recovery/execute` (`Authorization: Bearer <RECOVERY_TOKEN>`)
Unified recovery execution endpoint for AI incident-response agents (exempt from rate limits and `traffic_drop_to_zero`). Accepts flexible JSON payloads:
```json
{
  "action": "auto | reconcile | rollback | config_rollback | update_config | restart | fix_double_booking | release_expired_holds | clear_queue | reset_chaos | <scenario_name>",
  "scenario": "optional target scenario name",
  "params": {},
  "reconcile": true,
  "reason": "optional audit note",
  "actor": "sentinel-agent"
}
```
Records a `recovery_executed` event in `/recent` (`app_events`) and returns `{ "ok": true, "action": ..., "result": ... }`.

### Admin Endpoints (`X-Admin-Key: <ADMIN_API_KEY>`)
- `POST /admin/reconcile` — Confirms `HELD`/`PENDING` bookings that have `CAPTURED` payments and expires overdue unpaid holds.
- `POST /admin/rollback` — Rolls back `APP_VERSION`/`GIT_SHA` to previous good release (`bad_release_active=false`), logs `deploy` rollback event, and optionally reconciles.
- `GET /admin/config` / `POST /admin/config` — View/update non-secret runtime toggles (`razorpay_circuit_breaker_enabled`, `razorpay_timeout_seconds`, etc.) backed by `config_history`.
- `POST /admin/config/rollback` — Restores the last-known-good `config_history` baseline.
- `POST /admin/restart` — Schedules exit code `42` so `backend/entrypoint.py` cleanly respawns the backend process, clearing all in-process chaos state.
