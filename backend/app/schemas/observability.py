from __future__ import annotations

from typing import Any
from pydantic import BaseModel


class HealthCheckItem(BaseModel):
    status: str
    latency_ms: float
    detail: str


class HealthResponse(BaseModel):
    status: str
    version: str
    git_sha: str
    deployed_at: str
    uptime_seconds: float
    checks: dict[str, HealthCheckItem]


class LogQueryResponse(BaseModel):
    count: int
    logs: list[dict[str, Any]]


class RecentTimelineResponse(BaseModel):
    count: int
    items: list[dict[str, Any]]
    requests: list[dict[str, Any]]
    events: list[dict[str, Any]]
