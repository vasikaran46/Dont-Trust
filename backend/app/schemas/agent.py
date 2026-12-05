from __future__ import annotations

from typing import Any
from pydantic import BaseModel, Field


class AgentBookRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    customer_name: str | None = Field(default="Guest User", max_length=120)
    customer_email: str | None = Field(default="guest@donttrust.app", max_length=255)
    customer_phone: str | None = Field(default="+919000000000", max_length=32)


class AgentToolCallTrace(BaseModel):
    tool: str
    arguments: dict[str, Any]
    outcome: str


class AgentBookResponse(BaseModel):
    reply: str
    model: str
    tool_calls: list[AgentToolCallTrace] = Field(default_factory=list)
    booking: dict[str, Any] | None = None
    request_id: str | None = None
