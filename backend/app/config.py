from __future__ import annotations

import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from dotenv import load_dotenv
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# Load root .env if present (works whether invoked from repo root or backend/)
_REPO_ROOT = Path(__file__).resolve().parents[2]
_ENV_FILE = _REPO_ROOT / ".env"
if _ENV_FILE.exists():
    load_dotenv(_ENV_FILE, override=False)


_PG_URI_RE = re.compile(r"^([^:/?#]+):(.*)@([^/@]+(?::\d+)?(?:/.*)?)$")


def normalize_database_url(raw_url: str) -> str:
    """Normalize Postgres URIs and percent-encode raw special chars in passwords."""
    url = (raw_url or "").strip()
    if url.startswith("postgres://"):
        url = "postgresql+psycopg://" + url[len("postgres://"):]
    elif url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]

    if url.startswith("postgresql+psycopg://"):
        rest = url[len("postgresql+psycopg://"):]
        m = _PG_URI_RE.match(rest)
        if m:
            user, password, host_and_path = m.groups()
            if any(ch in password for ch in "@#?/:&=+ !*'(),"):
                password = quote(password, safe="")
            return f"postgresql+psycopg://{user}:{password}@{host_and_path}"
    return url


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(_ENV_FILE) if _ENV_FILE.exists() else None,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Application & release metadata
    app_name: str = Field(default="dont-trust", alias="APP_NAME")
    app_env: str = Field(default="development", alias="APP_ENV")
    app_version: str = Field(default="1.0.0", alias="APP_VERSION")
    git_sha: str = Field(default="dev-local", alias="GIT_SHA")
    previous_app_version: str = Field(default="1.0.0", alias="PREVIOUS_APP_VERSION")
    previous_git_sha: str = Field(default="dev-local", alias="PREVIOUS_GIT_SHA")
    host: str = Field(default="0.0.0.0", alias="HOST")
    port: int = Field(default=8000, alias="PORT")

    # Database
    database_url: str = Field(
        default="sqlite:///./dont_trust_local.db",
        alias="DATABASE_URL",
    )
    supabase_url: str = Field(default="", alias="SUPABASE_URL")
    supabase_anon_key: str = Field(default="", alias="SUPABASE_ANON_KEY")
    supabase_service_role_key: str = Field(default="", alias="SUPABASE_SERVICE_ROLE_KEY")
    sentinel_ro_password: str = Field(default="sentinel_readonly_dev_pass", alias="SENTINEL_RO_PASSWORD")

    # Razorpay (TEST MODE ONLY)
    razorpay_key_id: str = Field(default="rzp_test_placeholder_key", alias="RAZORPAY_KEY_ID")
    razorpay_key_secret: str = Field(default="placeholder_test_secret", alias="RAZORPAY_KEY_SECRET")
    razorpay_webhook_secret: str = Field(default="placeholder_webhook_secret", alias="RAZORPAY_WEBHOOK_SECRET")
    razorpay_circuit_breaker_enabled: bool = Field(default=True, alias="RAZORPAY_CIRCUIT_BREAKER_ENABLED")
    razorpay_timeout_seconds: float = Field(default=5.0, alias="RAZORPAY_TIMEOUT_SECONDS")

    # Adaption Labs LLM API
    adaption_api_key: str = Field(default="", alias="ADAPTION_API_KEY")
    adaption_base_url: str = Field(default="https://api.adaptionlabs.ai/api/v1", alias="ADAPTION_BASE_URL")
    adaption_model: str = Field(default="qwen3.5-397b", alias="ADAPTION_MODEL")
    llm_timeout_seconds: float = Field(default=20.0, alias="LLM_TIMEOUT_SECONDS")

    # Chaos, Security & Admin
    chaos_enabled: bool = Field(default=True, alias="CHAOS_ENABLED")
    admin_api_key: str = Field(default="change_me_admin_api_key", alias="ADMIN_API_KEY")
    recovery_token: str = Field(default="change_me_recovery_token", alias="RECOVERY_TOKEN")
    metrics_bearer_token: str = Field(default="change_me_metrics_bearer_token", alias="METRICS_BEARER_TOKEN")
    require_metrics_auth: bool = Field(default=False, alias="REQUIRE_METRICS_AUTH")
    rate_limit_rpm: int = Field(default=600, alias="RATE_LIMIT_RPM")
    booking_hold_minutes: int = Field(default=5, alias="BOOKING_HOLD_MINUTES")
    invariant_refresh_seconds: int = Field(default=30, alias="INVARIANT_REFRESH_SECONDS")
    sentinel_webhook_url: str = Field(default="http://localhost:8000/alerts-sink", alias="SENTINEL_WEBHOOK_URL")
    cors_origins: str = Field(
        default="http://localhost:5173,http://127.0.0.1:5173",
        alias="CORS_ORIGINS",
    )

    @property
    def normalized_database_url(self) -> str:
        return normalize_database_url(self.database_url)

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


def validate_razorpay_test_mode(key_id: str | None) -> None:
    """Refuse to start if a live Razorpay key prefix is configured."""
    if not key_id:
        return
    cleaned = key_id.strip()
    if cleaned.startswith("rzp_live_"):
        raise RuntimeError(
            "FATAL SECURITY GUARD: Live Razorpay key detected (rzp_live_*). "
            "Only Razorpay TEST MODE keys (rzp_test_*) are allowed."
        )


class RuntimeConfig:
    """Thread-safe mutable runtime configuration layer for safe overrides & rollbacks."""

    def __init__(self, base: Settings) -> None:
        self._lock = threading.RLock()
        self.base = base
        self.deployed_at: datetime = datetime.now(timezone.utc)
        self.start_monotonic: float = 0.0
        self.reset_to_base()

    def reset_to_base(self) -> None:
        with self._lock:
            self.app_version: str = self.base.app_version
            self.git_sha: str = self.base.git_sha
            self.previous_app_version: str = self.base.previous_app_version
            self.previous_git_sha: str = self.base.previous_git_sha
            self.razorpay_key_id: str = self.base.razorpay_key_id
            self.razorpay_key_secret: str = self.base.razorpay_key_secret
            self.razorpay_webhook_secret: str = self.base.razorpay_webhook_secret
            self.razorpay_circuit_breaker_enabled: bool = self.base.razorpay_circuit_breaker_enabled
            self.razorpay_timeout_seconds: float = self.base.razorpay_timeout_seconds
            self.adaption_api_key: str = self.base.adaption_api_key
            self.hidden_env_vars: set[str] = set()
            self.bad_release_active: bool = False

    def get_env_value(self, key: str) -> str:
        with self._lock:
            if key in self.hidden_env_vars:
                return ""
            mapping = {
                "DATABASE_URL": self.base.database_url,
                "RAZORPAY_KEY_ID": self.razorpay_key_id,
                "RAZORPAY_KEY_SECRET": self.razorpay_key_secret,
                "RAZORPAY_WEBHOOK_SECRET": self.razorpay_webhook_secret,
                "ADAPTION_API_KEY": self.adaption_api_key,
                "ADMIN_API_KEY": self.base.admin_api_key,
            }
            return mapping.get(key, os.environ.get(key, ""))

    def export_safe_snapshot(self) -> dict[str, Any]:
        """Return non-secret config state suitable for config_history & /recent."""
        with self._lock:
            return {
                "app_version": self.app_version,
                "git_sha": self.git_sha,
                "razorpay_circuit_breaker_enabled": self.razorpay_circuit_breaker_enabled,
                "razorpay_timeout_seconds": self.razorpay_timeout_seconds,
                "bad_release_active": self.bad_release_active,
                "hidden_env_vars": sorted(self.hidden_env_vars),
                "razorpay_secret_overridden": self.razorpay_key_secret != self.base.razorpay_key_secret,
            }

    def apply_safe_snapshot(self, snapshot: dict[str, Any]) -> None:
        with self._lock:
            if "app_version" in snapshot:
                self.app_version = str(snapshot["app_version"])
            if "git_sha" in snapshot:
                self.git_sha = str(snapshot["git_sha"])
            if "razorpay_circuit_breaker_enabled" in snapshot:
                self.razorpay_circuit_breaker_enabled = bool(snapshot["razorpay_circuit_breaker_enabled"])
            if "razorpay_timeout_seconds" in snapshot:
                self.razorpay_timeout_seconds = float(snapshot["razorpay_timeout_seconds"])
            if "bad_release_active" in snapshot:
                self.bad_release_active = bool(snapshot["bad_release_active"])
            if "hidden_env_vars" in snapshot:
                self.hidden_env_vars = set(snapshot["hidden_env_vars"])
            if snapshot.get("razorpay_secret_overridden") is False:
                self.razorpay_key_secret = self.base.razorpay_key_secret


settings = Settings()
validate_razorpay_test_mode(settings.razorpay_key_id)
runtime_config = RuntimeConfig(settings)
