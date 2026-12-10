from datetime import date

from sqlalchemy import insert, select
from sqlalchemy.dialects.mysql import insert as mysql_insert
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


def insert_pending_reservation(session: Session, channel: str, external_id: str) -> None:
    # 행 없을 때만 호출, 동시 신규 요청 대비 ODKU (ADR 0002 2단계)
    statement = mysql_insert(Reservation).values(
        channel=channel, external_id=external_id, status=ReservationStatus.PENDING.value
    )
    session.execute(statement.on_duplicate_key_update(id=Reservation.id))


def _ota_key(channel: str, external_id: str) -> tuple:
    return (Reservation.channel == channel, Reservation.external_id == external_id)


def ota_reservation_exists(session: Session, channel: str, external_id: str) -> bool:
    # 잠금 없는 확인, 없는 키에 FOR UPDATE 시 gap 락 데드락 회피 (ADR 0002)
    return session.execute(select(Reservation.id).where(*_ota_key(channel, external_id))).first() is not None


def lock_ota_reservation(session: Session, channel: str, external_id: str) -> Reservation | None:
    return session.execute(
        select(Reservation)
        .where(*_ota_key(channel, external_id))
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()


def list_ota_reservations_since(session: Session, channel: str, since: date) -> list:
    # 대사 비교용 한 번에 조회, pending은 객실·날짜 없어 제외 (ADR 0005)
    return session.execute(
        select(
            Reservation.external_id,
            Reservation.status,
            Reservation.room_type_id,
            Reservation.check_in,
            Reservation.check_out,
        ).where(
            Reservation.channel == channel,
            Reservation.status != ReservationStatus.PENDING.value,
            Reservation.check_out > since,
        )
    ).all()
