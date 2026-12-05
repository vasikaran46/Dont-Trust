from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, status

from app.config import settings
from app.services import chaos_service

router = APIRouter(prefix="/chaos", tags=["chaos"])


def require_chaos_enabled() -> None:
    if not settings.chaos_enabled:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Chaos engineering endpoints are disabled (CHAOS_ENABLED=false)",
        )


@router.get("/status", dependencies=[Depends(require_chaos_enabled)])
def chaos_status() -> dict[str, Any]:
    return chaos_service.get_chaos_status()


@router.post("/reset", dependencies=[Depends(require_chaos_enabled)])
def chaos_reset() -> dict[str, Any]:
    return chaos_service.reset_all_chaos()


@router.post("/{scenario}", dependencies=[Depends(require_chaos_enabled)])
def trigger_chaos(
    scenario: str,
    params: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    try:
        return chaos_service.inject_scenario(scenario, params=params)
    except chaos_service.UnknownChaosScenarioError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
