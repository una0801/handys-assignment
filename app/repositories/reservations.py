from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from app.domain import ReservationRequest
from app.models import APP_CHANNEL, Reservation, ReservationStatus


def insert_app_reservation(session: Session, request: ReservationRequest) -> int:
    result = session.execute(
        insert(Reservation).values(
            room_type_id=request.room_type_id,
            channel=APP_CHANNEL,
            external_id=None,
            check_in=request.check_in,
            check_out=request.check_out,
            status=ReservationStatus.CONFIRMED.value,
        )
    )
    return result.inserted_primary_key[0]


def lock_reservation(session: Session, reservation_id: int) -> Reservation | None:
    # FOR UPDATE로 최신 커밋 값을 읽고, identity map 값 대신 DB 값으로 덮어씀
    return session.execute(
        select(Reservation)
        .where(Reservation.id == reservation_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
