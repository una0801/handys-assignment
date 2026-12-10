from enum import Enum

from sqlalchemy.orm import Session

from app.clients.ota import OtaClient, OtaLookupError, OtaReservation
from app.domain import OtaEvent, stay_date_deltas, stay_dates
from app.models import HOLDING_STATUSES, OpsTaskType, Reservation, ReservationStatus
from app.repositories import channel_events as channel_event_repo
from app.repositories import inventory as inventory_repo
from app.repositories import ops_tasks as ops_task_repo
from app.repositories import reservations as reservation_repo


class ApplyOutcome(str, Enum):
    APPLIED = "applied"
    DUPLICATE = "duplicate"
    OTA_NOT_FOUND = "ota_not_found"
    RECONCILE_MISMATCH = "reconcile_mismatch"


# OTA 상태는 이 두 값만 PMS 상태로 매핑, 그 외는 조회 실패로 보고 재전송에 맡김
_OTA_STATUS_MAP = {
    "confirmed": ReservationStatus.CONFIRMED.value,
    "cancelled": ReservationStatus.CANCELLED.value,
}


class _DuplicateEvent(Exception):
    pass


class _NothingToApply(Exception):
    pass


def apply_ota_event(session: Session, event: OtaEvent, ota_client: OtaClient) -> ApplyOutcome:
    # OtaLookupError, OperationalError는 롤백 후 그대로 던짐 (재전송 유도)
    try:
        return _apply_in_transaction(session, event, ota_client)
    except _DuplicateEvent:
        return ApplyOutcome.DUPLICATE


def _apply_in_transaction(session: Session, event: OtaEvent, ota_client: OtaClient) -> ApplyOutcome:
    try:
        with session.begin():
            _record_event(session, event)
            reservation = _lock_or_create_reservation(session, event)
            # 예약 행 락 안에서 조회해 조회 순서와 커밋 순서를 맞춤 (ADR 0002)
            found = ota_client.fetch_reservation(event.channel, event.external_id)
            if found is None:
                return _handle_not_found(session, reservation, event)
            pms_status = _to_pms_status(found)
            if _room_type_changed(reservation, found, pms_status):
                # 객실 타입 변경은 자동 반영 안 함, 운영자 확인
                _add_reconcile_task(session, reservation, event, "room_type_changed")
                return ApplyOutcome.RECONCILE_MISMATCH
            _sync_with_ota(session, reservation, found, pms_status)
            return ApplyOutcome.APPLIED
    except _NothingToApply:
        # OTA·PMS 모두 예약 없음: 롤백 후 수신 기록만 별도 트랜잭션 (ADR 0004)
        with session.begin():
            _record_event(session, event)
        return ApplyOutcome.OTA_NOT_FOUND


def _record_event(session: Session, event: OtaEvent) -> None:
    if not channel_event_repo.insert_channel_event(session, event):
        raise _DuplicateEvent


def _lock_or_create_reservation(session: Session, event: OtaEvent) -> Reservation:
    # 존재 확인은 잠금 없이, 확인이 늦어도 ODKU가 중복 처리 (ADR 0002 1~2단계)
    if not reservation_repo.ota_reservation_exists(session, event.channel, event.external_id):
        reservation_repo.insert_pending_reservation(session, event.channel, event.external_id)
    return reservation_repo.lock_ota_reservation(session, event.channel, event.external_id)


def _to_pms_status(found: OtaReservation) -> str:
    pms_status = _OTA_STATUS_MAP.get(found.status)
    if pms_status is None:
        raise OtaLookupError(f"unknown ota status: {found.status}")
    return pms_status


def _room_type_changed(reservation: Reservation, found: OtaReservation, pms_status: str) -> bool:
    # 우리 DB가 재고를 잡은 상태에서 차감 객실이 다를 때만, 그 외는 OTA 기준 반영
    return (
        pms_status == ReservationStatus.CONFIRMED.value
        and reservation.status in HOLDING_STATUSES
        and reservation.room_type_id != found.room_type_id
    )


def _add_reconcile_task(session: Session, reservation: Reservation, event: OtaEvent, reason: str) -> None:
    ops_task_repo.add_open_task_once(
        session,
        reservation.id,
        OpsTaskType.RECONCILE_MISMATCH,
        {"event_id": event.event_id, "reason": reason},
    )


def _handle_not_found(session: Session, reservation: Reservation, event: OtaEvent) -> ApplyOutcome:
    if reservation.status == ReservationStatus.PENDING.value:
        raise _NothingToApply
    if reservation.status in HOLDING_STATUSES:
        # 일시 장애 404일 수 있어 재고는 그대로, 운영자 확인 (ADR 0002)
        _add_reconcile_task(session, reservation, event, "ota_not_found")
        return ApplyOutcome.RECONCILE_MISMATCH
    return ApplyOutcome.OTA_NOT_FOUND


def _sync_with_ota(
    session: Session, reservation: Reservation, found: OtaReservation, pms_status: str
) -> None:
    released = (
        stay_dates(reservation.check_in, reservation.check_out)
        if reservation.status in HOLDING_STATUSES
        else ()
    )
    reserved = (
        stay_dates(found.check_in, found.check_out)
        if pms_status == ReservationStatus.CONFIRMED.value
        else ()
    )
    # 복구는 우리 DB 객실, 차감은 OTA 객실 (둘 다 있으면 같은 객실)
    released_room_type_id = reservation.room_type_id
    reservation.room_type_id = found.room_type_id
    reservation.check_in = found.check_in
    reservation.check_out = found.check_out
    reservation.status = pms_status
    for stay_date, delta in stay_date_deltas(released, reserved):
        if delta > 0:
            inventory_repo.add_sold(session, found.room_type_id, stay_date)
        else:
            inventory_repo.release_room(session, released_room_type_id, stay_date)
