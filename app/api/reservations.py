from datetime import date

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, model_validator
from sqlalchemy.orm import Session

from app.db import get_session
from app.domain import is_valid_stay
from app.models import ReservationStatus
from app.services.booking import (
    NotCancellableError,
    ReservationNotFoundError,
    ReservationRequest,
    SoldOutError,
    cancel_reservation,
    create_reservation,
)

router = APIRouter(prefix="/reservations")


class ReservationBody(BaseModel):
    room_type_id: int
    check_in: date
    check_out: date

    @model_validator(mode="after")
    def check_out_after_check_in(self) -> "ReservationBody":
        if not is_valid_stay(self.check_in, self.check_out):
            raise ValueError("check_out must be after check_in")
        return self


@router.post("", status_code=status.HTTP_201_CREATED)
def post_reservation(body: ReservationBody, session: Session = Depends(get_session)) -> dict:
    request = ReservationRequest(body.room_type_id, body.check_in, body.check_out)
    try:
        reservation_id = create_reservation(session, request)
    except SoldOutError:
        raise HTTPException(status.HTTP_409_CONFLICT, "sold out")
    return {"id": reservation_id, "status": ReservationStatus.CONFIRMED.value}


@router.post("/{reservation_id}/cancel")
def post_cancel(reservation_id: int, session: Session = Depends(get_session)) -> dict:
    try:
        cancel_reservation(session, reservation_id)
    except ReservationNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "reservation not found")
    except NotCancellableError:
        raise HTTPException(status.HTTP_409_CONFLICT, "ota reservation is cancelled on ota")
    return {"id": reservation_id, "status": ReservationStatus.CANCELLED.value}
