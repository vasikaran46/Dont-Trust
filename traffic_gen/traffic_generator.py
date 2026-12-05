"""Standalone traffic simulator for dont-trust.

Simulates browsing movies, checking 50-seat maps, creating bookings,
completing Razorpay test-mode verification / webhooks, and hitting the AI agent.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import random
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx
from dotenv import load_dotenv

_REPO_ROOT = Path(__file__).resolve().parents[1]
if (_REPO_ROOT / ".env").exists():
    load_dotenv(_REPO_ROOT / ".env", override=False)


def _compute_payment_sig(order_id: str, payment_id: str, secret: str) -> str:
    return hmac.new(
        secret.encode("utf-8"),
        f"{order_id}|{payment_id}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _compute_webhook_sig(raw_body: bytes, secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()


def run_single_journey(
    client: httpx.Client,
    base_url: str,
    rzp_secret: str,
    webhook_secret: str,
    use_agent_prob: float = 0.2,
) -> str:
    try:
        movies_resp = client.get(f"{base_url}/movies", timeout=5.0)
        if movies_resp.status_code != 200:
            return f"movies:{movies_resp.status_code}"
        movies = movies_resp.json()
        if not movies:
            return "movies:empty"

        movie = random.choice(movies)
        show = random.choice(movie["shows"])

        seats_resp = client.get(f"{base_url}/shows/{show['id']}/seats", timeout=5.0)
        if seats_resp.status_code != 200:
            return f"seats:{seats_resp.status_code}"
        seats = [s for s in seats_resp.json()["seats"] if s["status"] == "AVAILABLE"]
        if not seats:
            return "seats:full"

        # Occasionally exercise the AI booking agent
        if random.random() < use_agent_prob:
            ag_resp = client.post(
                f"{base_url}/agent/book",
                json={
                    "message": f"Book 1 seat for {movie['title']}",
                    "customer_name": "Traffic User",
                    "customer_email": "traffic@example.com",
                    "customer_phone": "+919800001122",
                },
                timeout=10.0,
            )
            return f"agent:{ag_resp.status_code}"

        chosen = random.sample(seats, k=min(len(seats), random.choice([1, 1, 2])))
        book_resp = client.post(
            f"{base_url}/bookings",
            json={
                "show_id": show["id"],
                "seat_ids": [s["id"] for s in chosen],
                "customer_name": f"User {uuid.uuid4().hex[:4]}",
                "customer_email": f"user_{uuid.uuid4().hex[:5]}@example.com",
                "customer_phone": "+919876543210",
            },
            timeout=6.0,
        )
        if book_resp.status_code != 201:
            return f"book:{book_resp.status_code}"

        booking = book_resp.json()
        order_id = booking["razorpay_order_id"]
        pay_id = f"pay_{uuid.uuid4().hex[:14]}"

        # 20% browse/abandon, 60% verify endpoint, 20% webhook capture
        roll = random.random()
        if roll < 0.2:
            return "abandoned_hold"
        if roll < 0.8:
            sig = _compute_payment_sig(order_id, pay_id, rzp_secret)
            v_resp = client.post(
                f"{base_url}/payments/verify",
                json={
                    "razorpay_order_id": order_id,
                    "razorpay_payment_id": pay_id,
                    "razorpay_signature": sig,
                },
                timeout=5.0,
            )
            return f"verify:{v_resp.status_code}"

        wh_payload = {
            "event": "payment.captured",
            "payload": {
                "payment": {
                    "entity": {
                        "id": pay_id,
                        "order_id": order_id,
                        "amount": booking["amount_paise"],
                        "email": "traffic@example.com",
                        "contact": "+919876543210",
                    }
                }
            },
        }
        raw = json.dumps(wh_payload).encode("utf-8")
        wh_sig = _compute_webhook_sig(raw, webhook_secret)
        wh_resp = client.post(
            f"{base_url}/webhooks/razorpay",
            content=raw,
            headers={
                "Content-Type": "application/json",
                "X-Razorpay-Signature": wh_sig,
                "X-Razorpay-Event-Id": f"evt_{uuid.uuid4().hex[:14]}",
            },
            timeout=5.0,
        )
        return f"webhook:{wh_resp.status_code}"
    except Exception as exc:
        return f"error:{type(exc).__name__}"


def main() -> int:
    parser = argparse.ArgumentParser(description="dont-trust traffic generator")
    parser.add_argument(
        "--base-url",
        default=os.environ.get("TRAFFIC_BASE_URL", "http://localhost:8000"),
    )
    parser.add_argument(
        "--rps",
        type=float,
        default=float(os.environ.get("TRAFFIC_RATE_RPS", "0.5")),
        help="Target journeys per second in steady mode",
    )
    parser.add_argument(
        "--burst",
        action="store_true",
        help="Run high-concurrency burst traffic",
    )
    parser.add_argument("--burst-count", type=int, default=40)
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--once", action="store_true", help="Run a single journey and exit")
    parser.add_argument("--duration", type=float, default=0.0, help="Stop after N seconds (0=forever)")
    args = parser.parse_args()

    base_url = args.base_url.rstrip("/")
    rzp_secret = os.environ.get("RAZORPAY_KEY_SECRET", "placeholder_test_secret")
    wh_secret = os.environ.get("RAZORPAY_WEBHOOK_SECRET", "placeholder_webhook_secret")

    if args.burst:
        print(f"[burst] Dispatching {args.burst_count} journeys with concurrency={args.concurrency} -> {base_url}")
        counts: dict[str, int] = {}
        with httpx.Client(trust_env=False) as client:
            with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
                futures = [
                    pool.submit(run_single_journey, client, base_url, rzp_secret, wh_secret)
                    for _ in range(args.burst_count)
                ]
                for fut in as_completed(futures):
                    res = fut.result()
                    counts[res] = counts.get(res, 0) + 1
        print(f"[burst] Complete: {counts}")
        return 0

    interval = 1.0 / max(0.05, args.rps)
    started = time.monotonic()
    with httpx.Client(trust_env=False) as client:
        while True:
            res = run_single_journey(client, base_url, rzp_secret, wh_secret)
            print(f"[traffic] journey={res}")
            if args.once:
                break
            if args.duration > 0 and (time.monotonic() - started) >= args.duration:
                break
            time.sleep(interval)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
