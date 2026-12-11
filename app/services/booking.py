from sqlalchemy.orm import Session

from app.domain import ReservationRequest, RoomTypeNotFoundError, stay_dates
from app.models import APP_CHANNEL, ReservationStatus
from app.repositories import inventory as inventory_repo
from app.repositories import reservations as reservation_repo
from app.repositories import room_types as room_type_repo


class SoldOutError(Exception):
    pass


class ReservationNotFoundError(Exception):
    pass


class NotCancellableError(Exception):
    pass


def create_reservation(session: Session, request: ReservationRequest) -> int:
    with session.begin():
        # 예약 INSERT 전 확인, FK 위반(1452)을 500으로 내보내지 않음
        if not room_type_repo.room_type_exists(session, request.room_type_id):
            raise RoomTypeNotFoundError
        # 예약 행 먼저: OTA 흐름과 락 순서 통일 (예약 행 → 재고 행)
        reservation_id = reservation_repo.insert_app_reservation(session, request)
        for stay_date in stay_dates(request.check_in, request.check_out):
            if not inventory_repo.reserve_room(session, request.room_type_id, stay_date):
                raise SoldOutError
        return reservation_id


def cancel_reservation(session: Session, reservation_id: int) -> None:
    with session.begin():
        reservation = reservation_repo.lock_reservation(session, reservation_id)
        if reservation is None:
            raise ReservationNotFoundError
        if reservation.channel != APP_CHANNEL:
            raise NotCancellableError
        if reservation.status == ReservationStatus.CANCELLED.value:
            return
        reservation.status = ReservationStatus.CANCELLED.value
        for stay_date in stay_dates(reservation.check_in, reservation.check_out):
            inventory_repo.release_room(session, reservation.room_type_id, stay_date)
