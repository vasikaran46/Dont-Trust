from __future__ import annotations

import json
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
MONITORING_DIR = REPO_ROOT / "monitoring"


def test_prometheus_and_alertmanager_configs_valid() -> None:
    prom_cfg = yaml.safe_load((MONITORING_DIR / "prometheus" / "prometheus.yml").read_text(encoding="utf-8"))
    assert prom_cfg["global"]["scrape_interval"] == "5s"
    assert "alerts.yml" in prom_cfg["rule_files"]
    scrape = prom_cfg["scrape_configs"][0]
    assert scrape["job_name"] == "dont-trust-api"
    assert scrape["metrics_path"] == "/metrics"
    assert scrape["authorization"]["type"] == "Bearer"

    alerts_cfg = yaml.safe_load((MONITORING_DIR / "prometheus" / "alerts.yml").read_text(encoding="utf-8"))
    rules = alerts_cfg["groups"][0]["rules"]
    alert_names = {r["alert"] for r in rules}
    expected_alerts = {
        "HighErrorRate",
        "HealthDown",
        "DBPoolSaturated",
        "RazorpayErrors",
        "PaidButPendingBookings",
        "DuplicateSeatBookings",
        "MemoryGrowth",
        "LatencyP95High",
        "TrafficDropToZero",
        "VersionChangedWithErrorSpike",
        "LLMRateLimited",
        "RestartLoop",
    }
    assert expected_alerts.issubset(alert_names)

    am_cfg = yaml.safe_load((MONITORING_DIR / "alertmanager" / "alertmanager.yml").read_text(encoding="utf-8"))
    assert am_cfg["receivers"][0]["webhook_configs"][0]["url"].endswith("/alerts-sink")


def test_grafana_provisioning_and_dashboard_panels(client) -> None:
    tc, _ = client
    metrics_text = tc.get("/metrics").text

    ds_cfg = yaml.safe_load(
        (MONITORING_DIR / "grafana" / "provisioning" / "datasources" / "prometheus.yml").read_text(encoding="utf-8")
    )
    assert ds_cfg["datasources"][0]["uid"] == "prometheus"
    assert ds_cfg["datasources"][0]["isDefault"] is True

    dash_prov = yaml.safe_load(
        (MONITORING_DIR / "grafana" / "provisioning" / "dashboards" / "dashboard.yml").read_text(encoding="utf-8")
    )
    assert dash_prov["providers"][0]["options"]["path"] == "monitoring/grafana/dashboards"

    dash = json.loads((MONITORING_DIR / "grafana" / "dashboards" / "dont-trust.json").read_text(encoding="utf-8"))
    assert dash["refresh"] == "5s"
    titles = " | ".join(p["title"] for p in dash["panels"])
    for keyword in ("Request Rate", "Error Rate", "p95 Latency", "Memory", "DB", "Dependencies", "Bookings", "Invariant", "Restarts", "Alerts"):
        assert keyword in titles

    # Verify every key metric referenced by alerts & panels exists in /metrics
    key_metrics = [
        "http_requests_total",
        "app_errors_total",
        "http_request_duration_seconds_bucket",
        "process_resident_memory_bytes",
        "process_cpu_seconds_total",
        "db_pool_in_use",
        "db_pool_size",
        "db_up",
        "razorpay_up",
        "razorpay_requests_total",
        "llm_requests_total",
        "bookings_total",
        "invariant_paid_but_pending_bookings",
        "invariant_duplicate_seat_bookings",
        "invariant_orphan_payments",
        "invariant_expired_holds_not_released",
        "app_restarts_total",
        "app_info",
        "failed_logins_total",
        "queue_depth",
    ]
    for m in key_metrics:
        assert m in metrics_text
