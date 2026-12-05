from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.schemas.agent import AgentBookRequest, AgentBookResponse
from app.services import agent_service, booking_service, razorpay_service

router = APIRouter(prefix="/agent", tags=["agent"])


@router.post("/book", response_model=AgentBookResponse)
def agent_book(
    payload: AgentBookRequest,
    db: Session = Depends(get_db),
) -> dict:
    try:
        return agent_service.run_booking_agent(
            db,
            message=payload.message,
            customer_name=payload.customer_name or "Guest User",
            customer_email=payload.customer_email or "guest@donttrust.app",
            customer_phone=payload.customer_phone or "+919000000000",
        )
    except agent_service.AgentRateLimitError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
        ) from exc
    except agent_service.AgentConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except agent_service.AgentUpstreamError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    except booking_service.SeatUnavailableError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except razorpay_service.RazorpayTimeoutError as exc:
        raise HTTPException(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail=str(exc)) from exc
