"""테스트 데이터 준비·검증용 text() SQL 헬퍼, 모델 클래스에 의존하지 않음"""
from datetime import date, timedelta

from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from tests.fakes import FakeNotifier

D1 = date(2026, 12, 24)
D2, D3, D4, D5 = (D1 + timedelta(days=i) for i in range(1, 5))
CHANNEL = "ota_a"
RETRYABLE = (1205, 1213)


def errno(exc_info):
    return exc_info.value.orig.args[0]


def add_room_type(session, name="standard"):
    session.execute(text("INSERT INTO room_types (name) VALUES (:name)"), {"name": name})
    room_type_id = session.execute(text("SELECT LAST_INSERT_ID()")).scalar_one()
    session.commit()
    return room_type_id


def add_inventory(session, room_type_id, stay_date="2026-12-24", total=1, sold=0):
    session.execute(
        text(
            "INSERT INTO inventory (room_type_id, stay_date, total, sold) "
            "VALUES (:rt, :d, :total, :sold)"
        ),
        {"rt": room_type_id, "d": stay_date, "total": total, "sold": sold},
    )
    session.commit()


def add_inventory_range(session, room_type_id, start, nights, total, sold=0):
    for i in range(nights):
        add_inventory(session, room_type_id, start + timedelta(days=i), total=total, sold=sold)


def add_reservation(
    session,
    room_type_id,
    channel="ota_a",
    external_id="X1",
    check_in="2026-12-24",
    check_out="2026-12-25",
    status="confirmed",
):
    session.execute(
        text(
            "INSERT INTO reservations "
            "(room_type_id, channel, external_id, check_in, check_out, status) "
            "VALUES (:rt, :ch, :ext, :ci, :co, :st)"
        ),
        {
            "rt": room_type_id,
            "ch": channel,
            "ext": external_id,
            "ci": check_in,
            "co": check_out,
            "st": status,
        },
    )
    reservation_id = session.execute(text("SELECT LAST_INSERT_ID()")).scalar_one()
    session.commit()
    return reservation_id


def add_app_reservation(session, room_type_id, check_in, check_out, status="confirmed"):
    return add_reservation(
        session, room_type_id, channel="app", external_id=None,
        check_in=check_in, check_out=check_out, status=status,
    )


def add_channel_event(session, channel="ota_a", event_id="E1", external_id="X1", event_type="created"):
    session.execute(
        text(
            "INSERT INTO channel_events (channel, event_id, external_id, event_type) "
            "VALUES (:ch, :ev, :ext, :type)"
        ),
        {"ch": channel, "ev": event_id, "ext": external_id, "type": event_type},
    )
    session.commit()


def add_ops_task(session, reservation_id, type_="overbooking", status="open"):
    session.execute(
        text(
            "INSERT INTO ops_tasks (type, reservation_id, detail, status) "
            "VALUES (:type, :rid, '{}', :status)"
        ),
        {"type": type_, "rid": reservation_id, "status": status},
    )
    session.commit()


def sold_of(fetch_scalar, room_type_id, stay_date):
    return fetch_scalar(
        "SELECT sold FROM inventory WHERE room_type_id = :rt AND stay_date = :d",
        {"rt": room_type_id, "d": stay_date},
    )


def status_of(fetch_scalar, reservation_id):
    return fetch_scalar("SELECT status FROM reservations WHERE id = :id", {"id": reservation_id})


# OTA 이벤트 서비스 호출용, app 모듈은 함수 안에서 import (구현 전에도 케이스별 실패 이유가 보이게)
def ota(room_type_id, check_in, check_out, status="confirmed", external_id="X1"):
    from app.clients.ota import OtaReservation

    return OtaReservation(
        external_id=external_id, status=status,
        room_type_id=room_type_id, check_in=check_in, check_out=check_out,
    )


def apply(session_factory, client, event_id, external_id="X1", event_type="created", notifier=None):
    # 서비스가 트랜잭션을 소유하므로 호출마다 새 세션, notifier는 ADR 0003 인자
    from app.domain import OtaEvent
    from app.services.ota_events import apply_ota_event

    with session_factory() as s:
        return apply_ota_event(
            s, OtaEvent(CHANNEL, event_id, external_id, event_type), client, notifier or FakeNotifier()
        )


def reconcile(session_factory, client, since, notifier=None):
    # 대사 서비스 호출용, 건별 트랜잭션은 서비스가 소유 (ADR 0005)
    from app.services.reconciliation import reconcile_channel

    with session_factory() as s:
        return reconcile_channel(s, CHANNEL, since, client, notifier or FakeNotifier())


def retry_retryable(results, send):
    # 1205·1213은 OTA 재전송에 맡기는 결과라 최대 3회 재전송
    for i, result in enumerate(results):
        for _ in range(3):
            if not (isinstance(result, OperationalError) and result.orig.args[0] in RETRYABLE):
                break
            try:
                result = send(i)
            except OperationalError as exc:
                result = exc
        results[i] = result
    return results


def reservation_of(session_factory, external_id="X1"):
    with session_factory() as s:
        return s.execute(
            text(
                "SELECT id, room_type_id, check_in, check_out, status FROM reservations "
                "WHERE channel = :ch AND external_id = :ext"
            ),
            {"ch": CHANNEL, "ext": external_id},
        ).mappings().one_or_none()


def count(fetch_scalar, table):
    return fetch_scalar(f"SELECT COUNT(*) FROM `{table}`")
