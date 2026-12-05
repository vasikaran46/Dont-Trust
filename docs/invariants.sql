-- ==============================================================================
-- dont trust (dont-trust) — Read-Only Sentinel Invariant Queries
-- Designed for execution under the read-only Postgres role: sentinel_ro
-- ==============================================================================

-- ------------------------------------------------------------------------------
-- 0. Role setup reference (also applied by Alembic 0002_sentinel_ro_role.py)
-- ------------------------------------------------------------------------------
-- CREATE ROLE sentinel_ro LOGIN PASSWORD 'sentinel_readonly_dev_pass';
-- REVOKE ALL ON SCHEMA public FROM sentinel_ro;
-- GRANT USAGE ON SCHEMA public TO sentinel_ro;
-- GRANT SELECT ON ALL TABLES IN SCHEMA public TO sentinel_ro;
-- ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO sentinel_ro;

-- ------------------------------------------------------------------------------
-- 1. Paid-but-pending bookings (matches metric: invariant_paid_but_pending_bookings)
--    Detects silent confirmation skips (paid_but_pending) and webhook failures (bad_release).
-- ------------------------------------------------------------------------------
SELECT
    b.id AS booking_id,
    b.booking_code,
    b.status AS booking_status,
    b.razorpay_order_id,
    p.razorpay_payment_id,
    p.status AS payment_status,
    p.amount_paise,
    b.updated_at
FROM bookings b
JOIN payments p
  ON (p.razorpay_order_id = b.razorpay_order_id OR p.booking_id = b.id)
WHERE p.status = 'CAPTURED'
  AND b.status IN ('HELD', 'PENDING')
ORDER BY b.created_at DESC;

-- ------------------------------------------------------------------------------
-- 2. Duplicate active seat bookings (matches metric: invariant_duplicate_seat_bookings)
--    Detects double_booking when seat locking / unique index is bypassed.
-- ------------------------------------------------------------------------------
SELECT
    b.show_id,
    b.seat_id,
    s.seat_code,
    COUNT(*) AS active_booking_count,
    ARRAY_AGG(b.id ORDER BY b.created_at) AS booking_ids,
    ARRAY_AGG(b.status ORDER BY b.created_at) AS statuses
FROM bookings b
JOIN seats s ON s.id = b.seat_id
WHERE b.status IN ('HELD', 'PENDING', 'CONFIRMED')
GROUP BY b.show_id, b.seat_id, s.seat_code
HAVING COUNT(*) > 1;

-- ------------------------------------------------------------------------------
-- 3. Orphan captured payments (matches metric: invariant_orphan_payments)
--    Detects captured payments without an active/confirmed booking.
-- ------------------------------------------------------------------------------
SELECT
    p.id AS payment_id,
    p.razorpay_order_id,
    p.razorpay_payment_id,
    p.amount_paise,
    p.status AS payment_status,
    b.id AS booking_id,
    b.status AS booking_status
FROM payments p
LEFT JOIN bookings b
  ON (b.id = p.booking_id OR b.razorpay_order_id = p.razorpay_order_id)
WHERE p.status = 'CAPTURED'
  AND (b.id IS NULL OR b.status NOT IN ('HELD', 'PENDING', 'CONFIRMED'));

-- ------------------------------------------------------------------------------
-- 4. Expired holds not released (matches metric: invariant_expired_holds_not_released)
-- ------------------------------------------------------------------------------
SELECT
    b.id AS booking_id,
    b.booking_code,
    b.show_id,
    b.seat_id,
    b.status,
    b.hold_expires_at
FROM bookings b
LEFT JOIN payments p
  ON p.razorpay_order_id = b.razorpay_order_id AND p.status = 'CAPTURED'
WHERE b.status IN ('HELD', 'PENDING')
  AND b.hold_expires_at < NOW()
  AND p.id IS NULL;

-- ------------------------------------------------------------------------------
-- 5. Stale / mismatched seat price integrity check (detects stale_price_bug)
-- ------------------------------------------------------------------------------
SELECT
    b.id AS booking_id,
    b.booking_code,
    s.seat_code,
    s.tier,
    s.price_paise AS expected_price_paise,
    b.amount_paise AS billed_amount_paise,
    (s.price_paise - b.amount_paise) AS discrepancy_paise,
    b.created_at
FROM bookings b
JOIN seats s ON s.id = b.seat_id
WHERE b.amount_paise <> s.price_paise
ORDER BY b.created_at DESC;

-- ------------------------------------------------------------------------------
-- 6. Recent deployment, config change, and incident timeline events
-- ------------------------------------------------------------------------------
SELECT
    id,
    event_type,
    version,
    detail_json,
    request_id,
    created_at
FROM app_events
ORDER BY created_at DESC
LIMIT 50;
