from __future__ import annotations

from pydantic import BaseModel


class AdminConfigUpdate(BaseModel):
    razorpay_circuit_breaker_enabled: bool | None = None
    razorpay_timeout_seconds: float | None = None
    app_version: str | None = None
    git_sha: str | None = None
    bad_release_active: bool | None = None
    mark_good_baseline: bool = False
    changed_by: str = "sentinel"


class AdminRollbackRequest(BaseModel):
    target_version: str | None = None
    target_git_sha: str | None = None
    reconcile: bool = False
    changed_by: str = "sentinel"


class AdminReconcileRequest(BaseModel):
    changed_by: str = "sentinel"
