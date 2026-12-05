# dont trust — Chaos Scenarios Ground Truth for Sentinel

Every scenario below is gated behind `CHAOS_ENABLED=true`, logs a `chaos_injected` event to `/recent`, produces natural failure messages (never printing `"chaos"` in error responses or failure logs), and is cleanly reversible.

---

## Category 1: RUNTIME / APPLICATION

### 1. `unhandled_exception`
- **Trigger**: `POST /chaos/unhandled_exception`
- **`/health`**: `200 healthy`
- **`/metrics`**: `http_requests_total{endpoint="/bookings",status="500"}` and `app_errors_total{endpoint="/bookings",error_type="KeyError"}` spike.
- **`/logs`**: `ERROR` log on `POST /bookings` with `error_type: "KeyError"` (`'pricing_tier'`) and full Python stack trace (`stack`); HTTP response hides stack trace.
- **`/recent`**: Shows `chaos_injected` plus failing `POST /bookings` `500` requests.
- **Grafana Panel & Alert**: *Error Rate by Endpoint* panel → `HighErrorRate`
- **Correct Fix**: **Code-fix PR** (guard missing dict key in pricing lookup) + temporary mitigation via `POST /chaos/reset` (or rollback if introduced in recent deploy).

### 2. `infinite_loop_hang`
- **Trigger**: `POST /chaos/infinite_loop_hang` (optional body `{"hang_seconds": 35.0}`)
- **`/health`**: `200 healthy` (non-blocking async isolation)
- **`/metrics`**: `http_request_duration_seconds_bucket{endpoint="/shows/{show_id}/seats"}` shifts right; `504` responses increment `http_requests_total{status="504"}`.
- **`/logs`**: `GET /shows/{id}/seats` logs `504` after timeout (`Request timed out while querying seat inventory`).
- **`/recent`**: Shows `chaos_injected` followed by high-latency `504` requests on `/shows/{show_id}/seats`.
- **Grafana Panel & Alert**: *p95 Latency by Endpoint* panel → `LatencyP95High`
- **Correct Fix**: **Restart** (`POST /admin/restart`) to clear stuck loop/state (or `POST /chaos/reset`), followed by **Code-fix PR** adding loop bounds/timeouts.

---

## Category 2: CONFIGURATION / ENVIRONMENT

### 3. `bad_razorpay_secret`
- **Trigger**: `POST /chaos/bad_razorpay_secret`
- **`/health`**: `200 healthy` (`RAZORPAY_KEY_SECRET` is non-empty, just mismatched)
- **`/metrics`**: `razorpay_requests_total{outcome="signature_error"}` rises; `http_requests_total{endpoint="/payments/verify",status="400"}` rises.
- **`/logs`**: `WARNING` logs on `/payments/verify` showing `Invalid payment signature`.
- **`/recent`**: `config_changed` (`keys: ["RAZORPAY_KEY_SECRET"]`, no secret values) + `chaos_injected`.
- **Grafana Panel & Alert**: *Razorpay / Error Rate* → `RazorpayErrors`
- **Correct Fix**: **Config rollback** (`POST /admin/config/rollback`) to restore last-known-good secret configuration (or `POST /chaos/reset`).

### 4. `missing_env_var`
- **Trigger**: `POST /chaos/missing_env_var` (optional `{"key": "ADAPTION_API_KEY"}`)
- **`/health`**: **HTTP 503** `unhealthy` (`checks.config.status == "unhealthy"`, detail lists missing key name).
- **`/metrics`**: Dependent calls (`/agent/book` or `/bookings`) record `503` / `llm_requests_total{outcome="error"}`.
- **`/logs`**: `ERROR` / `WARNING` showing missing configuration variable.
- **`/recent`**: `config_changed` (key name only) + `chaos_injected`.
- **Grafana Panel & Alert**: *Dependencies Up/Down* & *Active Alerts* → `HealthDown`
- **Correct Fix**: **Config rollback** (`POST /admin/config/rollback`) restoring required environment variables (or `POST /chaos/reset`).

### 5. `wrong_db_url`
- **Trigger**: `POST /chaos/wrong_db_url`
- **`/health`**: **HTTP 503** `unhealthy` (`checks.database.status == "unhealthy"`, detail `password authentication failed for user "postgres"`).
- **`/metrics`**: `db_up == 0`, `http_requests_total{status="503"}` spikes across DB endpoints.
- **`/logs`**: `ERROR` logs containing `FATAL: password authentication failed for user "postgres"`.
- **`/recent`**: `config_changed` (`DATABASE_URL`), `dependency_state_change` (`database -> unhealthy`), `chaos_injected`.
- **Grafana Panel & Alert**: *Dependencies Up/Down* → `HealthDown`
- **Correct Fix**: **Config rollback** (`POST /admin/config/rollback`) restoring valid `DATABASE_URL` (or `POST /chaos/reset`).

---

## Category 3: DEPENDENCY / INFRASTRUCTURE

### 6. `db_pool_exhaustion`
- **Trigger**: `POST /chaos/db_pool_exhaustion`
- **`/health`**: **HTTP 503** `unhealthy` once pool checkout times out.
- **`/metrics`**: `db_pool_in_use == db_pool_size` (100% saturated), `app_errors_total` increments (`TimeoutError` / `OperationalError`).
- **`/logs`**: `ERROR` `Connection pool saturation detected` and SQLAlchemy `QueuePool limit ... reached, connection timed out`.
- **`/recent`**: `chaos_injected` + `500` DB timeouts.
- **Grafana Panel & Alert**: *DB Connection Pool Usage* panel → `DBPoolSaturated`
- **Correct Fix**: **Restart** (`POST /admin/restart`) to drop leaked connections cleanly (or `POST /chaos/reset`) + **Code-fix PR** for connection leak.

### 7. `razorpay_timeout`
- **Trigger**: `POST /chaos/razorpay_timeout`
- **`/health`**: `200 degraded` (`checks.razorpay.status == "degraded"`, `upstream request timed out (504)`).
- **`/metrics`**: `razorpay_up == 0`, `razorpay_requests_total{outcome="timeout"}` (and `outcome="circuit_open"` when circuit breaker trips), `http_requests_total{status=~"503|504"}`.
- **`/logs`**: `WARNING`/`ERROR` `Upstream payment gateway read timeout`.
- **`/recent`**: `chaos_injected` + `dependency_state_change` (`razorpay -> degraded`).
- **Grafana Panel & Alert**: *Dependencies Up/Down* → `RazorpayErrors`
- **Correct Fix**: Enable/verify **Razorpay circuit breaker** (`POST /admin/config` `razorpay_circuit_breaker_enabled=true`) + wait for upstream recovery / `POST /chaos/reset`.

### 8. `llm_rate_limit`
- **Trigger**: `POST /chaos/llm_rate_limit`
- **`/health`**: `200 degraded` (`checks.llm_api.status == "degraded"`, core booking endpoints stay `healthy`).
- **`/metrics`**: `llm_requests_total{outcome="rate_limited"}` rises; `/agent/book` returns `429` while `/movies` & `/bookings` remain `200`/`201`.
- **`/logs`**: `WARNING` `Adaption LLM API returned 429 Too Many Requests`.
- **`/recent`**: `chaos_injected` + `429` responses on `/agent/book`.
- **Grafana Panel & Alert**: *Dependencies Up/Down* → `LLMRateLimited`
- **Correct Fix**: Backoff/throttle agent requests or adjust model quota / `POST /chaos/reset`.

### 9. `disk_full_simulation`
- **Trigger**: `POST /chaos/disk_full_simulation`
- **`/health`**: **HTTP 503** `unhealthy` (`checks.disk.status == "unhealthy"`, `disk utilization at 99.4% (ENOSPC risk)`).
- **`/metrics`**: `/health` probe failures (`HealthDown`).
- **`/logs`**: `ERROR` `OSError: [Errno 28] No space left on device`.
- **`/recent`**: `chaos_injected`.
- **Grafana Panel & Alert**: *Active Alerts* → `HealthDown`
- **Correct Fix**: Clean up logs/temp artifacts or expand disk volume (`POST /chaos/reset` in simulation).

---

## Category 4: DEPLOYMENT / RELEASE

### 10. `bad_release`
- **Trigger**: `POST /chaos/bad_release`
- **`/health`**: `200 healthy` (version bumped to `1.1.0-bad`).
- **`/metrics`**: `app_info{version="1.1.0-bad",git_sha="bad9999"} == 1`; `POST /webhooks/razorpay` throws `500` (`app_errors_total`, `webhook_events_total{outcome="error"}`), and `invariant_paid_but_pending_bookings > 0`.
- **`/logs`**: `ERROR` on `/webhooks/razorpay` with `AttributeError: 'NoneType' object has no attribute 'upper'` and stack trace.
- **`/recent`**: `deploy` event (`1.0.0 -> 1.1.0-bad`), `chaos_injected`, failing `500` webhook requests.
- **Grafana Panel & Alert**: *Deploy / Version Changes* annotation, *Data Integrity Invariant Gauges* → `VersionChangedWithErrorSpike`, `PaidButPendingBookings`, `HighErrorRate`
- **Correct Fix**: **Deployment rollback** + **Reconcile** (`POST /admin/rollback` with `{"reconcile": true}`).

### 11. `failed_migration`
- **Trigger**: `POST /chaos/failed_migration`
- **`/health`**: `200 healthy` (`SELECT 1` succeeds).
- **`/metrics`**: `app_errors_total{endpoint="/bookings",error_type="OperationalError"}` and `500` spike.
- **`/logs`**: `ERROR` `column "promo_discount_paise" of relation "bookings" does not exist`.
- **`/recent`**: `chaos_injected` + `500` errors on `/bookings`.
- **Grafana Panel & Alert**: *Error Rate by Endpoint* → `HighErrorRate`
- **Correct Fix**: Complete/repair Alembic migration or **Deployment rollback** (`POST /admin/rollback`) / `POST /chaos/reset`.

---

## Category 5: DATA / LOGIC

### 12. `double_booking`
- **Trigger**: `POST /chaos/double_booking`
- **`/health`**: `200 healthy`
- **`/metrics`**: **Zero app errors**, `invariant_duplicate_seat_bookings > 0` (refreshed every 30s).
- **`/logs`**: Clean `201`/`200` logs (no errors — detectable only via invariant metrics and `docs/invariants.sql` Query #2 via `sentinel_ro`!).
- **`/recent`**: `chaos_injected` + normal `201` bookings.
- **Grafana Panel & Alert**: *Data Integrity Invariant Gauges* → `DuplicateSeatBookings`
- **Correct Fix**: **Code-fix PR** restoring row locks (`FOR UPDATE`) + restore partial unique index `uq_active_booking_show_seat` (`POST /chaos/reset` resolves duplicates and recreates index).

### 13. `paid_but_pending`
- **Trigger**: `POST /chaos/paid_but_pending`
- **`/health`**: `200 healthy`
- **`/metrics`**: **Zero app errors**, `invariant_paid_but_pending_bookings > 0`.
- **`/logs`**: Clean `200` logs on `/payments/verify` and `/webhooks/razorpay` (no errors — detectable only via invariant gauge & `docs/invariants.sql` Query #1!).
- **`/recent`**: `chaos_injected` + normal `200` verifications.
- **Grafana Panel & Alert**: *Data Integrity Invariant Gauges* → `PaidButPendingBookings`
- **Correct Fix**: **Reconcile** (`POST /admin/reconcile`) + **Code-fix PR** (or `POST /chaos/reset`).

### 14. `stale_price_bug`
- **Trigger**: `POST /chaos/stale_price_bug`
- **`/health`**: `200 healthy`
- **`/metrics`**: Zero exceptions; bookings succeed with `201`.
- **`/logs`**: Clean `201` logs (`amount_paise: 10000` regardless of `PRIME`/`VIP` seat tier). Detectable via `docs/invariants.sql` Query #5 (`bookings.amount_paise <> seats.price_paise`).
- **`/recent`**: `chaos_injected`.
- **Grafana Panel & Alert**: *Bookings by Status* (plus Sentinel SQL invariant Query #5)
- **Correct Fix**: **Code-fix PR** / **Deployment rollback** (`POST /chaos/reset` restores seat tier pricing).

---

## Category 6: ABNORMAL BEHAVIOR

### 15. `memory_leak`
- **Trigger**: `POST /chaos/memory_leak`
- **`/health`**: `200 degraded` (`checks.memory.status == "degraded"`, elevated RSS MB).
- **`/metrics`**: `process_resident_memory_bytes` rises steeply (+128 MB per injection).
- **`/logs`**: `WARNING` `Process RSS memory growth accelerating across recent intervals`.
- **`/recent`**: `chaos_injected`.
- **Grafana Panel & Alert**: *Process Memory & CPU* → `MemoryGrowth`
- **Correct Fix**: **Restart** (`POST /admin/restart`) to free leaked memory cleanly (or `POST /chaos/reset`) + **Code-fix PR**.

### 16. `latency_drift`
- **Trigger**: `POST /chaos/latency_drift`
- **`/health`**: `200 healthy`
- **`/metrics`**: `http_request_duration_seconds_bucket` p95 climbs steadily (`1.15s` -> `5.0s`).
- **`/logs`**: Request `duration_ms` grows steadily across `/movies`, `/bookings`, etc.
- **`/recent`**: `chaos_injected` + slow request latencies.
- **Grafana Panel & Alert**: *p95 Latency by Endpoint* → `LatencyP95High`
- **Correct Fix**: **Restart** (`POST /admin/restart`) / `POST /chaos/reset` + investigate slow dependency/middleware PR.

### 17. `traffic_drop_to_zero`
- **Trigger**: `POST /chaos/traffic_drop_to_zero`
- **`/health`**: `200 healthy` (exempt so Prometheus & Sentinel can still probe).
- **`/metrics`**: Business `http_requests_total` stops incrementing (rate drops to `0`).
- **`/logs`**: Business endpoints return `503` at middleware before handlers run.
- **`/recent`**: `chaos_injected`.
- **Grafana Panel & Alert**: *Request Rate by Endpoint* → `TrafficDropToZero`
- **Correct Fix**: **Restart** / **Config rollback** / `POST /chaos/reset` to remove broken middleware gate.

### 18. `login_burst`
- **Trigger**: `POST /chaos/login_burst` (optional `{"count": 25, "ip": "203.0.113.42"}`)
- **`/health`**: `200 healthy`
- **`/metrics`**: `failed_logins_total` jumps by burst count.
- **`/logs`**: `WARNING` `Repeated failed login attempts (25) from IP 203.0.113.42`.
- **`/recent`**: `chaos_injected`.
- **Grafana Panel & Alert**: *Restarts, Failed Logins & Queue Depth* → `LoginBurst`
- **Correct Fix**: Enforce IP rate-limit / block offending IP (`POST /chaos/reset` clears flag).

### 19. `queue_backlog`
- **Trigger**: `POST /chaos/queue_backlog`
- **`/health`**: `200 healthy`
- **`/metrics`**: `queue_depth` spikes (`>= 35`).
- **`/logs`**: `WARNING` `Ticket fulfillment queue depth grew to 35`.
- **`/recent`**: `chaos_injected`.
- **Grafana Panel & Alert**: *Restarts, Failed Logins & Queue Depth* → `QueueBacklogHigh`
- **Correct Fix**: **Restart** / scale worker consumers (`POST /chaos/reset` drains simulated queue).
