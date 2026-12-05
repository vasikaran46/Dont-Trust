from __future__ import annotations

import json

import httpx

from app.config import runtime_config
from app.services import agent_service


def test_agent_adaption_tool_calling_loop(client, monkeypatch) -> None:
    tc, _ = client
    monkeypatch.setenv("ADAPTION_OFFLINE_SIMULATION", "false")
    runtime_config.adaption_api_key = "pt_live_real_mocked_transport_key"

    movies = tc.get("/movies").json()
    show_id = movies[0]["shows"][0]["id"]
    seats = tc.get(f"/shows/{show_id}/seats").json()["seats"]
    target_seat_id = seats[15]["id"]

    recorded_requests: list[dict] = []

    def fake_httpx_post(url, headers=None, json=None, timeout=None):
        recorded_requests.append({"url": url, "headers": headers or {}, "body": json})
        turn = len(recorded_requests)
        if turn == 1:
            payload = {
                "id": "resp_1",
                "model": "qwen3.5-397b",
                "output": [
                    {
                        "type": "function_call",
                        "call_id": "call_movies_1",
                        "name": "list_movies",
                        "arguments": "{}",
                    }
                ],
            }
        elif turn == 2:
            payload = {
                "id": "resp_2",
                "model": "qwen3.5-397b",
                "output": [
                    {
                        "type": "function_call",
                        "call_id": "call_seats_2",
                        "name": "get_show_seats",
                        "arguments": f'{{"show_id": {show_id}}}',
                    }
                ],
            }
        elif turn == 3:
            payload = {
                "id": "resp_3",
                "model": "qwen3.5-397b",
                "output": [
                    {
                        "type": "function_call",
                        "call_id": "call_book_3",
                        "name": "create_booking",
                        "arguments": f'{{"show_id": {show_id}, "seat_ids": [{target_seat_id}]}}',
                    }
                ],
            }
        else:
            payload = {
                "id": "resp_4",
                "model": "qwen3.5-397b",
                "output_text": "Your seat is held! Complete Razorpay payment within 5 minutes.",
            }
        return httpx.Response(200, json=payload)

    monkeypatch.setattr(httpx, "post", fake_httpx_post)

    resp = tc.post(
        "/agent/book",
        headers={"X-Request-ID": "req-agent-999"},
        json={
            "message": "Book 1 seat for Amaran first show",
            "customer_name": "Divya",
            "customer_email": "divya@example.com",
            "customer_phone": "+919876500123",
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["booking"] is not None
    assert data["booking"]["status"] == "PENDING"
    assert [t["tool"] for t in data["tool_calls"]] == [
        "list_movies",
        "get_show_seats",
        "create_booking",
    ]
    # Verify X-Request-ID & Bearer token forwarded to Adaption API
    assert recorded_requests[0]["url"].endswith("/responses")
    assert recorded_requests[0]["headers"]["Authorization"] == "Bearer pt_live_real_mocked_transport_key"
    assert recorded_requests[0]["headers"]["X-Request-ID"] == "req-agent-999"
    assert "llm_requests_total" in tc.get("/metrics").text

    # Confirm seat is genuinely locked in shared booking_service (UI cannot double book it)
    dup = tc.post(
        "/bookings",
        json={
            "show_id": show_id,
            "seat_ids": [target_seat_id],
            "customer_name": "UI User",
            "customer_email": "ui@example.com",
            "customer_phone": "+919000000088",
        },
    )
    assert dup.status_code == 409


def test_agent_upstream_429_and_missing_key(client, monkeypatch) -> None:
    tc, _ = client
    monkeypatch.setenv("ADAPTION_OFFLINE_SIMULATION", "false")
    runtime_config.adaption_api_key = "pt_live_real_mocked_transport_key"

    def fake_429(url, headers=None, json=None, timeout=None):
        return httpx.Response(429, json={"error": "rate_limit_exceeded"})

    monkeypatch.setattr(httpx, "post", fake_429)
    r429 = tc.post("/agent/book", json={"message": "Book Amaran"})
    assert r429.status_code == 429
    assert 'llm_requests_total{outcome="rate_limited"}' in tc.get("/metrics").text

    # Missing ADAPTION_API_KEY fails cleanly with 503
    runtime_config.hidden_env_vars.add("ADAPTION_API_KEY")
    try:
        r503 = tc.post("/agent/book", json={"message": "Book Amaran"})
        assert r503.status_code == 503
    finally:
        runtime_config.hidden_env_vars.clear()


def test_agent_offline_fallback_planner(client, monkeypatch) -> None:
    tc, _ = client
    monkeypatch.setenv("ADAPTION_OFFLINE_SIMULATION", "true")
    resp = tc.post(
        "/agent/book",
        json={
            "message": "Book 2 Prime seats for Maharaja",
            "customer_name": "Surya",
            "customer_email": "surya@example.com",
            "customer_phone": "+919777666555",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["booking"] is not None
    assert body["booking"]["movie_title"] == "Maharaja"
    assert len(body["booking"]["seats"]) == 2
    assert all(s["tier"] == "PRIME" for s in body["booking"]["seats"])
