from datetime import date
from pathlib import Path as FilePath
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.ota_events import ota_channel
from app.api.reservations import ReservationBody
from app.clients.demo_ota import demo_ota_client
from app.clients.ota import OtaReservation
from app.db import get_session
from app.models import Reservation
from app.services.demo import get_snapshot, reset_demo
from app.settings import is_demo_enabled

DEMO_PAGE = FilePath(__file__).resolve().parent.parent / "static" / "demo.html"


def require_demo_enabled() -> None:
    if not is_demo_enabled():
        raise HTTPException(status.HTTP_404_NOT_FOUND)


router = APIRouter(prefix="/demo", include_in_schema=False, dependencies=[Depends(require_demo_enabled)])


class ResetBody(BaseModel):
    total_rooms: int = Field(ge=1)
    stay_date: date


class OtaReservationBody(ReservationBody):
    status: Literal["confirmed", "cancelled"]


@router.post("/reset")
def post_reset(body: ResetBody, session: Session = Depends(get_session)) -> dict:
    return {"room_type_id": reset_demo(session, body.total_rooms, body.stay_date)}


@router.put("/ota/{channel}/reservations/{external_id}")
def put_ota_reservation(
    body: OtaReservationBody,
    external_id: Annotated[str, Path(max_length=Reservation.__table__.c.external_id.type.length)],
    channel: str = Depends(ota_channel),
) -> dict:
    demo_ota_client.put(
        channel, OtaReservation(external_id, body.status, body.room_type_id, body.check_in, body.check_out)
    )
    return {"channel": channel, "external_id": external_id}


@router.get("/snapshot")
def get_demo_snapshot(session: Session = Depends(get_session)) -> dict:
    reservations, ops_tasks = get_snapshot(session)
    return {
        "reservations": [
            {
                "id": r.id, "channel": r.channel, "external_id": r.external_id, "status": r.status,
                "room_type_id": r.room_type_id, "check_in": r.check_in, "check_out": r.check_out,
            }
            for r in reservations
        ],
        "ops_tasks": [{"reservation_id": t.reservation_id, "type": t.type, "status": t.status} for t in ops_tasks],
    }


@router.get("")
def get_demo_page() -> FileResponse:
    return FileResponse(DEMO_PAGE, media_type="text/html")
