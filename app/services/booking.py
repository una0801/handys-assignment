from datetime import date, timedelta
from typing import Iterator

from sqlalchemy.orm import Session

from app.domain import ReservationRequest
from app.models import APP_CHANNEL, ReservationStatus
from app.repositories import inventory as inventory_repo
from app.repositories import reservations as reservation_repo


class SoldOutError(Exception):
    pass


class ReservationNotFoundError(Exception):
    pass


class NotCancellableError(Exception):
    pass


def stay_dates(check_in: date, check_out: date) -> Iterator[date]:
    # 체크아웃 날은 숙박일 아님, 오름차순 고정으로 날짜 겹치는 트랜잭션 간 데드락 방지
    for i in range((check_out - check_in).days):
        yield check_in + timedelta(days=i)


def create_reservation(session: Session, request: ReservationRequest) -> int:
    with session.begin():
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
