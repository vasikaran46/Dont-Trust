from __future__ import annotations

import os
import sys
from pathlib import Path

# Ensure backend/ and repo root are importable
BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
for _p in (str(BACKEND_DIR), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# Set deterministic test defaults before importing app settings
os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("RAZORPAY_KEY_ID", "rzp_test_unit_key")
os.environ.setdefault("RAZORPAY_KEY_SECRET", "unit_test_secret")
os.environ.setdefault("RAZORPAY_WEBHOOK_SECRET", "unit_webhook_secret")
os.environ.setdefault("ADAPTION_API_KEY", "pt_live_unit_test_key")
os.environ.setdefault("ADMIN_API_KEY", "unit_admin_secret")
os.environ.setdefault("RECOVERY_TOKEN", "unit_recovery_secret")
os.environ.setdefault("CHAOS_ENABLED", "true")
os.environ.setdefault("RATE_LIMIT_RPM", "10000")

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from app.config import runtime_config, settings
from app.db.seed import seed_database
from app.db.session import get_session_factory, init_engine
from app.main import create_app


@pytest.fixture()
def isolated_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Provide a fresh migrated & seeded database per test module/function."""
    db_file = tmp_path / "test_dont_trust.db"
    db_url = f"sqlite:///{db_file.as_posix()}"

    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("RAZORPAY_OFFLINE_SIMULATION", "true")
    settings.database_url = db_url
    runtime_config.reset_to_base()

    alembic_cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    command.upgrade(alembic_cfg, "head")

    engine = init_engine(db_url)
    factory = get_session_factory()
    with factory() as db:
        seed_database(db)

    yield factory

    engine.dispose()


@pytest.fixture()
def client(isolated_db):
    app = create_app()
    with TestClient(app) as tc:
        yield tc, isolated_db
