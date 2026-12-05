from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.config import runtime_config, settings
from app.observability.context import get_request_id
from app.observability.metrics import record_llm_call
from app.services import booking_service
from app.services.chaos_state import chaos_state

logger = logging.getLogger("dont_trust.agent")


class AgentRateLimitError(Exception):
    pass


class AgentConfigError(Exception):
    pass


class AgentUpstreamError(Exception):
    pass


AGENT_SYSTEM_INSTRUCTIONS = (
    "You are Kani, the AI cinema concierge for 'dont trust' movie ticket booking. "
    "Always use the provided tools to inspect movies, showtimes, and available seats before booking. "
    "Never invent movie IDs, show IDs, seat IDs, or prices. "
    "When the user wants to book tickets, find the matching movie and show, pick available seats "
    "matching their requested tier/count, and call create_booking to hold the seats and generate "
    "the Razorpay order. Report the booking code, seat codes, total in INR, and order ID clearly."
)

AGENT_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "name": "list_movies",
        "description": "List all movies and their showtimes with available seat counts.",
        "parameters": {
            "type": "object",
            "properties": {
                "language": {
                    "type": "string",
                    "description": "Optional language filter, e.g. Tamil",
                }
            },
            "required": [],
        },
    },
    {
        "type": "function",
        "name": "get_show_seats",
        "description": "Fetch the 50-seat layout, pricing tiers, and current availability for a show.",
        "parameters": {
            "type": "object",
            "properties": {
                "show_id": {
                    "type": "integer",
                    "description": "Show ID from list_movies",
                }
            },
            "required": ["show_id"],
        },
    },
    {
        "type": "function",
        "name": "create_booking",
        "description": "Hold seats for 5 minutes and create a Razorpay test order for payment.",
        "parameters": {
            "type": "object",
            "properties": {
                "show_id": {"type": "integer"},
                "seat_ids": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "description": "List of available seat IDs to book",
                },
                "customer_name": {"type": "string"},
                "customer_email": {"type": "string"},
                "customer_phone": {"type": "string"},
            },
            "required": ["show_id", "seat_ids"],
        },
    },
    {
        "type": "function",
        "name": "get_booking",
        "description": "Check the current status and ticket details of an existing booking by ID or booking_code.",
        "parameters": {
            "type": "object",
            "properties": {
                "booking_identifier": {"type": "string"},
            },
            "required": ["booking_identifier"],
        },
    },
]


def _json_safe(obj: Any) -> Any:
    return json.loads(json.dumps(obj, default=str))


def _execute_tool(
    db: Session,
    name: str,
    arguments: dict[str, Any],
    *,
    default_name: str,
    default_email: str,
    default_phone: str,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Thin wrapper delegating strictly to booking_service — zero separate business logic."""
    if name == "list_movies":
        movies = booking_service.list_movies(db, language=arguments.get("language"))
        compact = [
            {
                "id": m["id"],
                "title": m["title"],
                "slug": m["slug"],
                "language": m["language"],
                "genre": m["genre"],
                "shows": [
                    {
                        "id": s["id"],
                        "theater_name": s["theater_name"],
                        "screen_name": s["screen_name"],
                        "show_time": str(s["show_time"]),
                        "available_seats": s["available_seats"],
                    }
                    for s in m["shows"]
                ],
            }
            for m in movies
        ]
        return {"movies": compact}, None

    if name == "get_show_seats":
        show_id = int(arguments["show_id"])
        data = booking_service.get_show_seats(db, show_id)
        avail = [
            {
                "id": s["id"],
                "seat_code": s["seat_code"],
                "tier": s["tier"],
                "price_paise": s["price_paise"],
            }
            for s in data["seats"]
            if s["status"] == "AVAILABLE"
        ]
        return {
            "show_id": show_id,
            "movie_title": data["movie_title"],
            "available_count": data["available_count"],
            "available_seats": avail,
        }, None

    if name == "create_booking":
        show_id = int(arguments["show_id"])
        seat_ids = [int(x) for x in arguments["seat_ids"]]
        booking = booking_service.create_booking(
            db,
            show_id=show_id,
            seat_ids=seat_ids,
            customer_name=str(arguments.get("customer_name") or default_name),
            customer_email=str(arguments.get("customer_email") or default_email),
            customer_phone=str(arguments.get("customer_phone") or default_phone),
        )
        safe_booking = _json_safe(booking)
        return safe_booking, safe_booking

    if name == "get_booking":
        b_id = str(arguments["booking_identifier"])
        booking = _json_safe(booking_service.get_booking(db, b_id))
        return booking, booking

    return {"error": f"Unknown tool: {name}"}, None


def _is_placeholder_llm_key(api_key: str) -> bool:
    if not api_key:
        return True
    markers = ("placeholder", "your_adaption", "unit_test", "demo")
    return any(m in api_key.lower() for m in markers)


def _extract_output_text(resp_json: dict[str, Any]) -> str:
    if resp_json.get("output_text"):
        return str(resp_json["output_text"])
    chunks: list[str] = []
    for item in resp_json.get("output", []):
        if item.get("type") == "message":
            for part in item.get("content", []):
                if part.get("type") in ("output_text", "text") and part.get("text"):
                    chunks.append(str(part["text"]))
        elif item.get("type") == "output_text" and item.get("text"):
            chunks.append(str(item["text"]))
    return "\n".join(chunks).strip()


def _call_adaption_responses(payload: dict[str, Any], api_key: str) -> dict[str, Any]:
    base_url = settings.adaption_base_url.rstrip("/")
    url = f"{base_url}/responses"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    rid = get_request_id()
    if rid:
        headers["X-Request-ID"] = rid

    started = time.perf_counter()
    try:
        resp = httpx.post(
            url,
            headers=headers,
            json=payload,
            timeout=settings.llm_timeout_seconds,
        )
    except httpx.TimeoutException as exc:
        record_llm_call("timeout", time.perf_counter() - started)
        raise AgentUpstreamError(f"LLM API request timed out: {exc}") from exc
    except httpx.HTTPError as exc:
        record_llm_call("error", time.perf_counter() - started)
        raise AgentUpstreamError(f"LLM API connection error: {exc}") from exc

    elapsed = time.perf_counter() - started
    if resp.status_code == 429:
        record_llm_call("rate_limited", elapsed)
        raise AgentRateLimitError("Rate limit exceeded on Adaption LLM API (HTTP 429)")
    if resp.status_code >= 500:
        record_llm_call("error", elapsed)
        raise AgentUpstreamError(f"LLM API upstream failure (HTTP {resp.status_code})")
    if resp.status_code >= 400:
        record_llm_call("error", elapsed)
        raise AgentUpstreamError(f"LLM API rejected request (HTTP {resp.status_code})")

    record_llm_call("success", elapsed)
    return resp.json()


def _run_offline_tool_plan(
    db: Session,
    message: str,
    *,
    customer_name: str,
    customer_email: str,
    customer_phone: str,
) -> dict[str, Any]:
    """Deterministic fallback tool-calling planner when no live ADAPTION_API_KEY is configured."""
    started = time.perf_counter()
    traces: list[dict[str, Any]] = []
    lower = message.lower()

    movies_res, _ = _execute_tool(
        db, "list_movies", {},
        default_name=customer_name, default_email=customer_email, default_phone=customer_phone,
    )
    traces.append({"tool": "list_movies", "arguments": {}, "outcome": "ok"})
    movies = movies_res["movies"]

    chosen_movie = movies[0]
    for m in movies:
        if m["title"].lower() in lower or str(m.get("slug", "")).lower() in lower:
            chosen_movie = m
            break

    show = chosen_movie["shows"][0]
    if "night" in lower or "evening" in lower or "19:30" in lower:
        show = chosen_movie["shows"][-1]
    elif "afternoon" in lower or "matinee" in lower:
        show = chosen_movie["shows"][1]

    seats_res, _ = _execute_tool(
        db, "get_show_seats", {"show_id": show["id"]},
        default_name=customer_name, default_email=customer_email, default_phone=customer_phone,
    )
    traces.append({"tool": "get_show_seats", "arguments": {"show_id": show["id"]}, "outcome": "ok"})

    # Browse-only query
    if any(w in lower for w in ("list", "show movies", "what movies", "playing")) and "book" not in lower:
        record_llm_call("success", time.perf_counter() - started)
        titles = ", ".join(m["title"] for m in movies)
        return {
            "reply": f"Now showing on dont trust: {titles}. Tell me a movie and seat count to hold tickets!",
            "model": f"{settings.adaption_model} (local-tool-sim)",
            "tool_calls": traces,
            "booking": None,
            "request_id": get_request_id() or None,
        }

    # Determine count & tier
    count_match = re.search(r"\b([1-6])\b", lower)
    seat_count = int(count_match.group(1)) if count_match else 1
    preferred_tier = None
    for tier in ("VIP", "PRIME", "CLASSIC"):
        if tier.lower() in lower:
            preferred_tier = tier
            break

    avail = seats_res["available_seats"]
    if preferred_tier:
        tier_matches = [s for s in avail if s["tier"] == preferred_tier]
        if len(tier_matches) >= seat_count:
            avail = tier_matches

    chosen_ids = [s["id"] for s in avail[:seat_count]]
    if not chosen_ids:
        record_llm_call("success", time.perf_counter() - started)
        return {
            "reply": f"Sorry, no available seats were found for {chosen_movie['title']}.",
            "model": f"{settings.adaption_model} (local-tool-sim)",
            "tool_calls": traces,
            "booking": None,
            "request_id": get_request_id() or None,
        }

    booking_args = {
        "show_id": show["id"],
        "seat_ids": chosen_ids,
        "customer_name": customer_name,
        "customer_email": customer_email,
        "customer_phone": customer_phone,
    }
    _, booking_obj = _execute_tool(
        db, "create_booking", booking_args,
        default_name=customer_name, default_email=customer_email, default_phone=customer_phone,
    )
    traces.append({"tool": "create_booking", "arguments": {"show_id": show["id"], "seat_ids": chosen_ids}, "outcome": "ok"})
    assert booking_obj is not None
    seat_codes = ", ".join(s["seat_code"] for s in booking_obj["seats"])
    inr = booking_obj["amount_paise"] / 100
    record_llm_call("success", time.perf_counter() - started)

    return {
        "reply": (
            f"Held {len(chosen_ids)} seat(s) ({seat_codes}) for {booking_obj['movie_title']} at "
            f"{booking_obj['theater_name']}. Booking code: {booking_obj['booking_code']} | "
            f"Total: ₹{inr:.2f} | Razorpay Order: {booking_obj['razorpay_order_id']}. "
            "Complete payment within 5 minutes!"
        ),
        "model": f"{settings.adaption_model} (local-tool-sim)",
        "tool_calls": traces,
        "booking": booking_obj,
        "request_id": get_request_id() or None,
    }


def run_booking_agent(
    db: Session,
    *,
    message: str,
    customer_name: str,
    customer_email: str,
    customer_phone: str,
) -> dict[str, Any]:
    if chaos_state.llm_rate_limit:
        record_llm_call("rate_limited", 0.02)
        logger.warning("LLM upstream returned 429 Too Many Requests")
        raise AgentRateLimitError("Rate limit exceeded; please retry shortly")

    api_key = runtime_config.get_env_value("ADAPTION_API_KEY")
    if not api_key:
        record_llm_call("error", 0.0)
        raise AgentConfigError("ADAPTION_API_KEY is not configured")

    offline_sim = os.environ.get("ADAPTION_OFFLINE_SIMULATION", "false").lower() == "true"
    if offline_sim or _is_placeholder_llm_key(api_key):
        return _run_offline_tool_plan(
            db,
            message,
            customer_name=customer_name,
            customer_email=customer_email,
            customer_phone=customer_phone,
        )

    traces: list[dict[str, Any]] = []
    latest_booking: dict[str, Any] | None = None

    payload: dict[str, Any] = {
        "model": settings.adaption_model,
        "instructions": AGENT_SYSTEM_INSTRUCTIONS,
        "input": message,
        "tools": AGENT_TOOLS,
        "store": True,
    }
    resp_json = _call_adaption_responses(payload, api_key)

    for _turn in range(6):
        output_items = resp_json.get("output", [])
        tool_calls = [item for item in output_items if item.get("type") == "function_call"]
        if not tool_calls:
            break

        tool_outputs: list[dict[str, Any]] = []
        for tc in tool_calls:
            fn_name = str(tc.get("name", ""))
            call_id = str(tc.get("call_id", ""))
            raw_args = tc.get("arguments") or "{}"
            try:
                parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            except Exception:
                parsed_args = {}

            try:
                result, maybe_booking = _execute_tool(
                    db,
                    fn_name,
                    parsed_args,
                    default_name=customer_name,
                    default_email=customer_email,
                    default_phone=customer_phone,
                )
                if maybe_booking is not None:
                    latest_booking = maybe_booking
                traces.append({"tool": fn_name, "arguments": parsed_args, "outcome": "ok"})
            except Exception as exc:
                result = {"error": f"{type(exc).__name__}: {exc}"}
                traces.append({"tool": fn_name, "arguments": parsed_args, "outcome": "error"})

            tool_outputs.append(
                {
                    "type": "function_call_output",
                    "call_id": call_id,
                    "output": json.dumps(result, default=str),
                }
            )

        follow_payload = {
            "model": settings.adaption_model,
            "previous_response_id": resp_json.get("id"),
            "input": tool_outputs,
            "tools": AGENT_TOOLS,
            "store": True,
        }
        resp_json = _call_adaption_responses(follow_payload, api_key)

    reply_text = _extract_output_text(resp_json) or "Booking request processed."
    return {
        "reply": reply_text,
        "model": str(resp_json.get("model") or settings.adaption_model),
        "tool_calls": traces,
        "booking": latest_booking,
        "request_id": get_request_id() or None,
    }
