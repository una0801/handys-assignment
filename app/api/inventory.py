from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.db import get_session
from app.services.inventory import RoomTypeNotFoundError, get_inventory

router = APIRouter(prefix="/room-types")


@router.get("/{room_type_id}/inventory")
def get_room_type_inventory(
    room_type_id: int,
    # from은 예약어라 alias 사용
    date_from: Annotated[date, Query(alias="from")],
    date_to: Annotated[date, Query(alias="to")],
    session: Session = Depends(get_session),
) -> list[dict]:
    if date_from > date_to:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "from must not be after to")
    try:
        rows = get_inventory(session, room_type_id, date_from, date_to)
    except RoomTypeNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "room type not found")
    return [{"stay_date": r.stay_date, "total": r.total, "sold": r.sold} for r in rows]
