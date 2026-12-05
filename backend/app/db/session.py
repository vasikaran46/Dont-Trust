from __future__ import annotations

import threading
import time
from collections.abc import Callable, Generator
from typing import Any

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import QueuePool

from app.config import normalize_database_url, settings

_engine_lock = threading.RLock()
_engine: Engine | None = None
_SessionLocal: sessionmaker[Session] | None = None

# Optional observability callbacks wired during Phase 3 initialization
_pool_metrics_callback: Callable[[int, int], None] | None = None
_query_duration_callback: Callable[[float], None] | None = None
_wrong_db_url_flag: bool = False
_failed_migration_flag: bool = False


def set_observability_callbacks(
    pool_cb: Callable[[int, int], None] | None = None,
    query_cb: Callable[[float], None] | None = None,
) -> None:
    global _pool_metrics_callback, _query_duration_callback
    _pool_metrics_callback = pool_cb
    _query_duration_callback = query_cb


def set_wrong_db_url_simulation(enabled: bool) -> None:
    global _wrong_db_url_flag
    _wrong_db_url_flag = enabled


def is_wrong_db_url_simulated() -> bool:
    return _wrong_db_url_flag


def set_failed_migration_simulation(enabled: bool) -> None:
    global _failed_migration_flag
    _failed_migration_flag = enabled


def is_failed_migration_simulated() -> bool:
    return _failed_migration_flag


def _pool_capacity(pool: QueuePool) -> int:
    max_overflow = max(0, int(getattr(pool, "_max_overflow", 0)))
    return max(1, pool.size() + max_overflow)


def _attach_engine_listeners(eng: Engine) -> None:
    @event.listens_for(eng, "checkout")
    def _on_checkout(dbapi_conn: Any, conn_record: Any, conn_proxy: Any) -> None:
        if _pool_metrics_callback is not None:
            pool = eng.pool
            if isinstance(pool, QueuePool):
                _pool_metrics_callback(pool.checkedout(), _pool_capacity(pool))

    @event.listens_for(eng, "checkin")
    def _on_checkin(dbapi_conn: Any, conn_record: Any) -> None:
        if _pool_metrics_callback is not None:
            pool = eng.pool
            if isinstance(pool, QueuePool):
                _pool_metrics_callback(pool.checkedout(), _pool_capacity(pool))

    @event.listens_for(eng, "before_cursor_execute")
    def _before_cursor_execute(
        conn: Any, cursor: Any, statement: str, parameters: Any, context: Any, executemany: bool
    ) -> None:
        conn.info.setdefault("_query_start_time", []).append(time.perf_counter())

    @event.listens_for(eng, "after_cursor_execute")
    def _after_cursor_execute(
        conn: Any, cursor: Any, statement: str, parameters: Any, context: Any, executemany: bool
    ) -> None:
        starts = conn.info.get("_query_start_time")
        if starts:
            elapsed = time.perf_counter() - starts.pop()
            if _query_duration_callback is not None:
                _query_duration_callback(elapsed)


def build_engine(database_url: str | None = None) -> Engine:
    url = normalize_database_url(database_url or settings.normalized_database_url)
    kwargs: dict[str, Any] = {"future": True, "pool_pre_ping": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
        kwargs["poolclass"] = QueuePool
        kwargs["pool_size"] = 8
        kwargs["max_overflow"] = 2
        kwargs["pool_timeout"] = 2.0
    else:
        kwargs["poolclass"] = QueuePool
        kwargs["pool_size"] = 10
        kwargs["max_overflow"] = 5
        kwargs["pool_timeout"] = 3.0

    eng = create_engine(url, **kwargs)
    if url.startswith("sqlite"):
        @event.listens_for(eng, "connect")
        def _set_sqlite_pragma(dbapi_connection: Any, connection_record: Any) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()
    _attach_engine_listeners(eng)
    return eng


def init_engine(database_url: str | None = None) -> Engine:
    global _engine, _SessionLocal
    with _engine_lock:
        if _engine is not None:
            _engine.dispose()
        _engine = build_engine(database_url)
        _SessionLocal = sessionmaker(bind=_engine, autoflush=False, autocommit=False, expire_on_commit=False)
        return _engine


def get_engine() -> Engine:
    global _engine
    with _engine_lock:
        if _engine is None:
            return init_engine()
        return _engine


def get_session_factory() -> sessionmaker[Session]:
    global _SessionLocal
    with _engine_lock:
        if _SessionLocal is None:
            init_engine()
        assert _SessionLocal is not None
        return _SessionLocal


def get_pool_stats() -> tuple[int, int]:
    eng = get_engine()
    pool = eng.pool
    if isinstance(pool, QueuePool):
        return pool.checkedout(), _pool_capacity(pool)
    return 0, 1


def get_db() -> Generator[Session, None, None]:
    if _wrong_db_url_flag:
        raise ConnectionError(
            'FATAL: password authentication failed for user "postgres" (SQLSTATE 28P01)'
        )
    factory = get_session_factory()
    db = factory()
    try:
        yield db
    finally:
        db.close()


def check_db_connectivity() -> tuple[bool, float, str]:
    start = time.perf_counter()
    if _wrong_db_url_flag:
        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        return False, latency_ms, 'password authentication failed for user "postgres"'
    try:
        factory = get_session_factory()
        with factory() as db:
            db.execute(text("SELECT 1"))
        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        return True, latency_ms, "connected"
    except Exception as exc:
        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        return False, latency_ms, f"{type(exc).__name__}: {exc}"
