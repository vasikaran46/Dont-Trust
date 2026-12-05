from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError, SQLAlchemyError

from app.config import runtime_config, settings, validate_razorpay_test_mode
from app.db.session import get_session_factory, set_observability_callbacks
from app.middleware.observability_mw import ObservabilityMiddleware
from app.middleware.rate_limit import RateLimitMiddleware
from app.observability.context import get_request_id
from app.observability.events import count_restart_events, record_app_event
from app.observability.logging import configure_structured_logging
from app.observability.metrics import (
    init_startup_metrics,
    record_booking_transition,
    record_failed_login,
    record_pool_stats,
    record_query_duration,
    record_razorpay_call,
    record_webhook_outcome,
    sync_app_info,
)
from app.routers import admin, agent, business, chaos, observability, recovery
from app.services import booking_service, razorpay_service
from app.services.invariant_service import refresh_invariants_safe

logger = logging.getLogger("dont_trust.main")


async def _invariant_background_loop(stop_event: asyncio.Event) -> None:
    interval = max(1, settings.invariant_refresh_seconds)
    while not stop_event.is_set():
        refresh_invariants_safe(get_session_factory())
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval)
        except asyncio.TimeoutError:
            continue


@asynccontextmanager
async def lifespan(app: FastAPI):
    validate_razorpay_test_mode(settings.razorpay_key_id)
    configure_structured_logging()

    runtime_config.start_monotonic = time.monotonic()

    set_observability_callbacks(pool_cb=record_pool_stats, query_cb=record_query_duration)
    razorpay_service.set_razorpay_metric_callback(record_razorpay_call)
    booking_service.set_booking_metric_callbacks(
        booking_cb=record_booking_transition,
        webhook_cb=record_webhook_outcome,
        login_cb=record_failed_login,
    )

    record_app_event(
        event_type="restart",
        detail={
            "version": runtime_config.app_version,
            "git_sha": runtime_config.git_sha,
            "reason": "process_boot",
        },
    )
    restarts = count_restart_events()
    init_startup_metrics(historical_restarts=restarts)
    sync_app_info()
    refresh_invariants_safe(get_session_factory())

    stop_event = asyncio.Event()
    bg_task = asyncio.create_task(_invariant_background_loop(stop_event))
    logger.info(
        f"Application started version={runtime_config.app_version} sha={runtime_config.git_sha}"
    )

    try:
        yield
    finally:
        stop_event.set()
        bg_task.cancel()
        try:
            await bg_task
        except asyncio.CancelledError:
            pass


def create_app() -> FastAPI:
    validate_razorpay_test_mode(settings.razorpay_key_id)
    configure_structured_logging()

    app = FastAPI(
        title="dont trust — Movie Ticket Booking API",
        version=runtime_config.app_version,
        lifespan=lifespan,
    )

    # Order: RateLimit (inner) -> Observability (mid) -> CORS (outer)
    app.add_middleware(RateLimitMiddleware)
    app.add_middleware(ObservabilityMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(ConnectionError)
    async def db_connection_error_handler(request: Request, exc: ConnectionError) -> JSONResponse:
        logger.exception(f"Database connection failure: {exc}")
        return JSONResponse(
            status_code=503,
            content={
                "error": "Database connection unavailable",
                "error_type": type(exc).__name__,
                "request_id": get_request_id(),
            },
        )

    @app.exception_handler(OperationalError)
    async def sqlalchemy_operational_handler(request: Request, exc: OperationalError) -> JSONResponse:
        logger.exception(f"Database operational error: {exc}")
        return JSONResponse(
            status_code=500,
            content={
                "error": "Database query error",
                "error_type": type(exc).__name__,
                "request_id": get_request_id(),
            },
        )

    @app.exception_handler(SQLAlchemyError)
    async def sqlalchemy_error_handler(request: Request, exc: SQLAlchemyError) -> JSONResponse:
        logger.exception(f"Database error: {exc}")
        return JSONResponse(
            status_code=500,
            content={
                "error": "Database processing error",
                "error_type": type(exc).__name__,
                "request_id": get_request_id(),
            },
        )

    @app.exception_handler(Exception)
    async def safe_unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.exception(
            f"Unhandled error processing {request.method} {request.url.path}: {type(exc).__name__}: {exc}"
        )
        return JSONResponse(
            status_code=500,
            content={
                "error": "Internal server error",
                "error_type": type(exc).__name__,
                "request_id": get_request_id(),
            },
        )

    app.include_router(observability.router)
    app.include_router(business.router)
    app.include_router(chaos.router)
    app.include_router(admin.router)
    app.include_router(recovery.router)
    app.include_router(agent.router)
    return app


app = create_app()
