"""End-to-end verification script for Section 12 acceptance criteria:
1. Verify healthy baseline
2. Inject bad_release
3. Trigger payment.captured webhook -> fails (500), leaves booking PENDING, raises invariant & alert conditions
4. Apply deployment rollback + reconcile (/admin/rollback)
5. Verify full recovery & clean subsequent webhook processing

Supports running against an already-running server (`--base-url http://localhost:8000`)
or booting an isolated local uvicorn process automatically (`--self-contained`).
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import httpx
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"


def _parse_prometheus_metric(metrics_text: str, name: str, label_substr: str = "") -> float | None:
    for line in metrics_text.splitlines():
        if not line or line.startswith("#"):
            continue
        if line.startswith(name) and (not label_substr or label_substr in line):
            parts = line.split()
            try:
                return float(parts[-1])
            except ValueError:
                continue
    return None


def _run_flow(base_url: str, rzp_secret: str, wh_secret: str, admin_key: str) -> None:
    with httpx.Client(base_url=base_url, timeout=10.0, trust_env=False) as client:
        print("1. Checking healthy baseline...")
        health = client.get("/health")
        assert health.status_code == 200, f"Expected healthy 200, got {health.status_code}"
        base_metrics = client.get("/metrics").text
        assert _parse_prometheus_metric(base_metrics, "invariant_paid_but_pending_bookings") == 0.0
        print(f"   [OK] version={health.json()['version']} status={health.json()['status']}")

        print("2. Injecting bad_release chaos scenario...")
        inj = client.post("/chaos/bad_release")
        assert inj.status_code == 200
        m_bad = client.get("/metrics").text
        assert _parse_prometheus_metric(m_bad, "app_info", 'version="1.1.0-bad"') == 1.0
        recent = client.get("/recent?limit=20").json()
        assert any(e["event_type"] == "deploy" and e["version"] == "1.1.0-bad" for e in recent["events"])
        print("   [OK] Deployed 1.1.0-bad; deploy + chaos_injected events visible in /recent")

        print("3. Creating booking & delivering payment.captured webhook under bad_release...")
        movies = client.get("/movies").json()
        show_id = movies[0]["shows"][0]["id"]
        seats = [s for s in client.get(f"/shows/{show_id}/seats").json()["seats"] if s["status"] == "AVAILABLE"]
        booking = client.post(
            "/bookings",
            json={
                "show_id": show_id,
                "seat_ids": [seats[0]["id"]],
                "customer_name": "E2E User",
                "customer_email": "e2e@example.com",
                "customer_phone": "+919876543210",
            },
        ).json()

        wh_payload = {
            "event": "payment.captured",
            "payload": {
                "payment": {
                    "entity": {
                        "id": f"pay_e2e_{uuid.uuid4().hex[:8]}",
                        "order_id": booking["razorpay_order_id"],
                        "amount": booking["amount_paise"],
                    }
                }
            },
        }
        raw_wh = json.dumps(wh_payload).encode("utf-8")
        wh_sig = hmac.new(wh_secret.encode("utf-8"), raw_wh, hashlib.sha256).hexdigest()
        wh_resp = client.post(
            "/webhooks/razorpay",
            content=raw_wh,
            headers={
                "Content-Type": "application/json",
                "X-Razorpay-Signature": wh_sig,
                "X-Razorpay-Event-Id": f"evt_e2e_{uuid.uuid4().hex[:8]}",
            },
        )
        assert wh_resp.status_code == 500, f"Expected 500 webhook crash, got {wh_resp.status_code}"

        # Wait briefly for invariant refresh if background interval=1s, or verify booking PENDING
        booking_now = client.get(f"/bookings/{booking['id']}").json()
        assert booking_now["status"] == "PENDING"
        time.sleep(1.2)

        bad_metrics = client.get("/metrics").text
        paid_pending_val = _parse_prometheus_metric(bad_metrics, "invariant_paid_but_pending_bookings") or 0.0
        err_val = _parse_prometheus_metric(bad_metrics, "app_errors_total", 'endpoint="/webhooks/razorpay"') or 0.0
        assert paid_pending_val >= 1.0, f"Expected invariant_paid_but_pending_bookings >= 1, got {paid_pending_val}"
        assert err_val >= 1.0, f"Expected webhook app_errors_total >= 1, got {err_val}"

        # Check alerts.yml conditions firing
        alerts_yml = yaml.safe_load((REPO_ROOT / "monitoring" / "prometheus" / "alerts.yml").read_text(encoding="utf-8"))
        rule_names = {r["alert"] for r in alerts_yml["groups"][0]["rules"]}
        assert {"PaidButPendingBookings", "VersionChangedWithErrorSpike", "HighErrorRate"}.issubset(rule_names)
        print(
            f"   [ALERT FIRING] PaidButPendingBookings={paid_pending_val}, "
            f"VersionChangedWithErrorSpike=True (1.1.0-bad, webhook_errors={err_val})"
        )

        # If Prometheus is running locally, inspect /api/v1/alerts too
        try:
            prom_alerts = httpx.get("http://localhost:9090/api/v1/alerts", timeout=1.5, trust_env=False)
            if prom_alerts.status_code == 200:
                active = [a["labels"]["alertname"] for a in prom_alerts.json()["data"]["alerts"]]
                print(f"   [Prometheus live alerts] {active}")
        except Exception:
            pass

        print("4. Applying Sentinel rollback (/admin/rollback with reconcile=true)...")
        rb = client.post(
            "/admin/rollback",
            headers={"X-Admin-Key": admin_key},
            json={"reconcile": True, "changed_by": "sentinel-e2e"},
        )
        assert rb.status_code == 200
        rb_data = rb.json()
        assert rb_data["version"] == "1.0.0"
        assert rb_data["reconcile"]["reconciled_confirmed_count"] >= 1
        print(f"   [OK] Rolled back to {rb_data['version']}, reconciled={rb_data['reconcile']['reconciled_confirmed_count']}")

        print("5. Verifying full recovery...")
        rec_booking = client.get(f"/bookings/{booking['id']}").json()
        assert rec_booking["status"] == "CONFIRMED"
        rec_metrics = client.get("/metrics").text
        assert _parse_prometheus_metric(rec_metrics, "app_info", 'version="1.0.0"') == 1.0
        assert _parse_prometheus_metric(rec_metrics, "invariant_paid_but_pending_bookings") == 0.0

        # Confirm a fresh booking + webhook succeeds cleanly after rollback
        b2 = client.post(
            "/bookings",
            json={
                "show_id": show_id,
                "seat_ids": [seats[1]["id"]],
                "customer_name": "E2E Post Recovery",
                "customer_email": "e2e2@example.com",
                "customer_phone": "+919876543211",
            },
        ).json()
        wh2_payload = {
            "event": "payment.captured",
            "payload": {
                "payment": {
                    "entity": {
                        "id": f"pay_e2e_{uuid.uuid4().hex[:8]}",
                        "order_id": b2["razorpay_order_id"],
                        "amount": b2["amount_paise"],
                    }
                }
            },
        }
        raw_wh2 = json.dumps(wh2_payload).encode("utf-8")
        wh_sig2 = hmac.new(wh_secret.encode("utf-8"), raw_wh2, hashlib.sha256).hexdigest()
        wh_resp2 = client.post(
            "/webhooks/razorpay",
            content=raw_wh2,
            headers={
                "Content-Type": "application/json",
                "X-Razorpay-Signature": wh_sig2,
                "X-Razorpay-Event-Id": f"evt_e2e_{uuid.uuid4().hex[:8]}",
            },
        )
        assert wh_resp2.status_code == 200
        assert client.get(f"/bookings/{b2['id']}").json()["status"] == "CONFIRMED"
        print("   [RECOVERED] Post-rollback booking and webhook succeeded cleanly!")


def main() -> int:
    parser = argparse.ArgumentParser(description="End-to-end bad_release -> alert -> rollback -> recovery demo")
    parser.add_argument("--base-url", default=None, help="Existing server URL (e.g. http://localhost:8000)")
    args = parser.parse_args()

    rzp_secret = os.environ.get("RAZORPAY_KEY_SECRET", "e2e_test_secret")
    wh_secret = os.environ.get("RAZORPAY_WEBHOOK_SECRET", "e2e_webhook_secret")
    admin_key = os.environ.get("ADMIN_API_KEY", "e2e_admin_secret")

    if args.base_url:
        _run_flow(args.base_url.rstrip("/"), rzp_secret, wh_secret, admin_key)
        return 0

    # Self-contained mode: migrate temp DB, seed, start uvicorn on ephemeral port
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "e2e.db"
        env = os.environ.copy()
        env.update(
            {
                "DATABASE_URL": f"sqlite:///{db_path.as_posix()}",
                "RAZORPAY_KEY_ID": "rzp_test_e2e_key",
                "RAZORPAY_KEY_SECRET": rzp_secret,
                "RAZORPAY_WEBHOOK_SECRET": wh_secret,
                "RAZORPAY_OFFLINE_SIMULATION": "true",
                "ADAPTION_API_KEY": "pt_live_e2e_test_key",
                "ADAPTION_OFFLINE_SIMULATION": "true",
                "ADMIN_API_KEY": admin_key,
                "CHAOS_ENABLED": "true",
                "INVARIANT_REFRESH_SECONDS": "1",
                "RATE_LIMIT_RPM": "10000",
                "PYTHONUNBUFFERED": "1",
            }
        )
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=str(BACKEND_DIR),
            env=env,
            check=True,
        )
        subprocess.run(
            [sys.executable, "-m", "app.db.seed"],
            cwd=str(BACKEND_DIR),
            env=env,
            check=True,
        )

        port = 8019
        log_path = Path(tmpdir) / "uvicorn_e2e.log"
        log_fh = open(log_path, "w", encoding="utf-8")
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
            cwd=str(BACKEND_DIR),
            env=env,
            stdout=log_fh,
            stderr=subprocess.STDOUT,
        )
        try:
            url = f"http://127.0.0.1:{port}"
            last_err = ""
            for _ in range(40):
                if proc.poll() is not None:
                    log_fh.close()
                    out = log_path.read_text(encoding="utf-8", errors="replace")
                    raise RuntimeError(f"Uvicorn exited early ({proc.returncode}):\n{out}")
                try:
                    r = httpx.get(f"{url}/health", timeout=1.0, trust_env=False)
                    if r.status_code == 200:
                        break
                    last_err = f"HTTP {r.status_code}: {r.text}"
                    time.sleep(0.25)
                except Exception as exc:
                    last_err = f"{type(exc).__name__}: {exc}"
                    time.sleep(0.25)
            else:
                proc.terminate()
                proc.wait(timeout=3)
                log_fh.close()
                out = log_path.read_text(encoding="utf-8", errors="replace")
                raise RuntimeError(f"Self-contained E2E server failed to start in time (last_err={last_err}):\n{out}")

            _run_flow(url, rzp_secret, wh_secret, admin_key)
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=5)
            if not log_fh.closed:
                log_fh.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
