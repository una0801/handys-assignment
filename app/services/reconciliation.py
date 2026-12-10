import logging
import uuid
from dataclasses import dataclass
from datetime import date
from enum import Enum

from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.clients.notifier import Notifier
from app.clients.ota import OtaClient, OtaLookupError
from app.db_errors import is_retryable
from app.domain import OtaEvent
from app.models import ReservationStatus
from app.repositories import reservations as reservation_repo
from app.services.ota_events import apply_ota_event

logger = logging.getLogger(__name__)

FAILED = "failed"
EVENT_TYPE = "reconcile"
_COMPARED_FIELDS = ("status", "room_type_id", "check_in", "check_out")


class MismatchKind(str, Enum):
    OTA_ONLY = "ota_only"
    PMS_ONLY = "pms_only"
    CHANGED = "changed"


@dataclass(frozen=True)
class ReconcileItem:
    external_id: str
    kind: MismatchKind
    fields: tuple[str, ...]
    result: str


def reconcile_channel(
    session: Session, channel: str, since: date, ota_client: OtaClient, notifier: Notifier
) -> list[ReconcileItem]:
    # 목록 조회 실패는 반영 전이라 그대로 던짐 (ADR 0005)
    listed = {r.external_id: r for r in ota_client.list_reservations(channel, since) if r.check_out > since}
    with session.begin():
        pms = {r.external_id: r for r in reservation_repo.list_ota_reservations_since(session, channel, since)}
    items = []
    for external_id, kind, fields in _find_mismatches(listed, pms):
        event = OtaEvent(channel, f"rc:{uuid.uuid4().hex}", external_id, EVENT_TYPE)
        items.append(ReconcileItem(external_id, kind, fields, _apply(session, event, ota_client, notifier)))
    return items


def _find_mismatches(listed: dict, pms: dict) -> list[tuple[str, MismatchKind, tuple[str, ...]]]:
    mismatches = []
    for external_id in sorted(listed.keys() | pms.keys()):
        ota_row, pms_row = listed.get(external_id), pms.get(external_id)
        if pms_row is None:
            # 한쪽에만 있는 취소 예약은 재고 영향 없음
            if ota_row.status != ReservationStatus.CANCELLED.value:
                mismatches.append((external_id, MismatchKind.OTA_ONLY, ()))
        elif ota_row is None:
            if pms_row.status != ReservationStatus.CANCELLED.value:
                mismatches.append((external_id, MismatchKind.PMS_ONLY, ()))
        else:
            fields = _changed_fields(ota_row, pms_row)
            if fields:
                mismatches.append((external_id, MismatchKind.CHANGED, fields))
    return mismatches


def _changed_fields(ota_row, pms_row) -> tuple[str, ...]:
    # PMS overbooked는 OTA confirmed와 같은 것으로 봄
    pms_status = (
        ReservationStatus.CONFIRMED.value
        if pms_row.status == ReservationStatus.OVERBOOKED.value
        else pms_row.status
    )
    pms_values = {**pms_row._asdict(), "status": pms_status}
    return tuple(f for f in _COMPARED_FIELDS if getattr(ota_row, f) != pms_values[f])


def _apply(session: Session, event: OtaEvent, ota_client: OtaClient, notifier: Notifier) -> str:
    # 건별 트랜잭션, 실패 건은 다음 대사에서 다시 잡힘
    try:
        return apply_ota_event(session, event, ota_client, notifier).value
    except OtaLookupError:
        logger.warning("reconcile lookup failed: %s", event.external_id, exc_info=True)
    except OperationalError as exc:
        if not is_retryable(exc):
            raise
        logger.warning("reconcile db retryable failed: %s", event.external_id, exc_info=True)
    return FAILED
