from __future__ import annotations

import os
from pathlib import Path

from fastapi.testclient import TestClient

from app.services.chaos_service import SCENARIO_CATEGORIES
from traffic_gen.traffic_generator import run_single_journey

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_docs_and_invariants_complete() -> None:
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    endpoints_doc = (REPO_ROOT / "docs" / "endpoints.md").read_text(encoding="utf-8")
    chaos_doc = (REPO_ROOT / "docs" / "chaos-scenarios.md").read_text(encoding="utf-8")
    invariants_sql = (REPO_ROOT / "docs" / "invariants.sql").read_text(encoding="utf-8")

    assert "start_all.ps1" in readme
    assert "/health" in endpoints_doc and "/metrics" in endpoints_doc and "/logs" in endpoints_doc
    for scenario in SCENARIO_CATEGORIES:
        assert scenario in chaos_doc, f"Missing scenario in docs/chaos-scenarios.md: {scenario}"
    assert "sentinel_ro" in invariants_sql
    assert "invariant_paid_but_pending_bookings" in invariants_sql
    assert "invariant_duplicate_seat_bookings" in invariants_sql
    assert "invariant_orphan_payments" in invariants_sql
    assert "invariant_expired_holds_not_released" in invariants_sql


def test_traffic_generator_single_journey_against_app(client, monkeypatch) -> None:
    tc, _ = client
    monkeypatch.setenv("ADAPTION_OFFLINE_SIMULATION", "true")
    secret = os.environ.get("RAZORPAY_KEY_SECRET", "unit_test_secret")
    wh_secret = os.environ.get("RAZORPAY_WEBHOOK_SECRET", "unit_webhook_secret")

    outcomes = [
        run_single_journey(tc, "", secret, wh_secret, use_agent_prob=0.0)
        for _ in range(5)
    ]
    assert all(
        o in ("verify:200", "webhook:200", "abandoned_hold")
        for o in outcomes
    ), f"Unexpected traffic outcomes: {outcomes}"

    agent_outcome = run_single_journey(tc, "", secret, wh_secret, use_agent_prob=1.0)
    assert agent_outcome == "agent:200"
