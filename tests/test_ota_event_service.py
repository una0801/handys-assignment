"""OTA 이벤트 반영 서비스: ADR 0002 재조회, ADR 0004 중복 차단·트랜잭션"""
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import date, timedelta

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import OperationalError

from app.services.booking import ReservationRequest, create_reservation
from tests.fakes import (
    INVENTORY_WRITE,
    FakeOtaClient,
    capture_inventory_writes,
    inject_db_error,
)
from tests.helpers import (
    add_app_reservation,
    add_inventory,
    add_inventory_range,
    add_ops_task,
    add_reservation,
    add_room_type,
    sold_of,
)

D1 = date(2026, 12, 24)
D2, D3, D4, D5 = (D1 + timedelta(days=i) for i in range(1, 5))
CHANNEL = "ota_a"
RETRYABLE = (1205, 1213)
RESERVATION_LOCK = re.compile(r"\bFROM\s+`?reservations`?\b.*\bFOR\s+UPDATE\b", re.I | re.S)


# app 모듈은 테스트 안에서 import, 구현 전에도 케이스별 실패 이유가 보이게
def outcome():
    from app.services.ota_events import ApplyOutcome

    return ApplyOutcome


def ota(room_type_id, check_in, check_out, status="confirmed", external_id="X1"):
    from app.clients.ota import OtaReservation

    return OtaReservation(
        external_id=external_id, status=status,
        room_type_id=room_type_id, check_in=check_in, check_out=check_out,
    )


def lookup_error():
    from app.clients.ota import OtaLookupError

    return OtaLookupError("timeout")


def apply(session_factory, client, event_id, external_id="X1", event_type="created"):
    # 서비스가 트랜잭션을 소유하므로 호출마다 새 세션
    from app.domain import OtaEvent
    from app.services.ota_events import apply_ota_event

    with session_factory() as s:
        return apply_ota_event(s, OtaEvent(CHANNEL, event_id, external_id, event_type), client)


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


def covering(fetch_scalar, room_type_id, stay_date):
    return fetch_scalar(
        "SELECT COUNT(*) FROM reservations WHERE room_type_id = :rt "
        "AND status IN ('confirmed', 'overbooked') AND check_in <= :d AND check_out > :d",
        {"rt": room_type_id, "d": stay_date},
    )


def unexpected(results, *allowed):
    return [r for r in results if r not in allowed]


@pytest.fixture
def fake():
    return FakeOtaClient()


# 상태 전이·재고

def test_OTA_생성_이벤트면_예약_확정과_숙박일만_차감(session, session_factory, room_type_id, fake, fetch_scalar):
    # ADR 0002 "생성 → 차감", 결정 1단계 pending 채움, ADR 0004 처리 순서 1, 부수효과
    other_room_type_id = add_room_type(session, "deluxe")
    add_inventory_range(session, room_type_id, D1, nights=4, total=2)
    add_inventory(session, other_room_type_id, D1, total=2)
    fake.set("X1", ota(room_type_id, D1, D4))

    result = apply(session_factory, fake, "E1")

    assert result == outcome().APPLIED
    row = reservation_of(session_factory)
    assert (row.room_type_id, row.check_in, row.check_out, row.status) == (room_type_id, D1, D4, "confirmed")
    for d in (D1, D2, D3):
        assert sold_of(fetch_scalar, room_type_id, d) == 1
    assert sold_of(fetch_scalar, room_type_id, D4) == 0
    assert sold_of(fetch_scalar, other_room_type_id, D1) == 0
    assert fetch_scalar(
        "SELECT COUNT(*) FROM channel_events WHERE channel = :ch AND event_id = 'E1' "
        "AND external_id = 'X1' AND event_type = 'created'",
        {"ch": CHANNEL},
    ) == 1
    assert fake.calls == [(CHANNEL, "X1")]


def test_OTA_취소_이벤트면_cancelled로_바뀌고_숙박일_복구_후_행_유지(session, session_factory, room_type_id, fake, fetch_scalar):
    # ADR 0002 "취소 → 복구", ADR 0003 행 삭제 안 함
    add_inventory_range(session, room_type_id, D1, nights=2, total=2, sold=1)
    add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D3)
    fake.set("X1", ota(room_type_id, D1, D3, status="cancelled"))

    assert apply(session_factory, fake, "E2", event_type="cancelled") == outcome().APPLIED

    assert reservation_of(session_factory).status == "cancelled"
    assert sold_of(fetch_scalar, room_type_id, D1) == 0
    assert sold_of(fetch_scalar, room_type_id, D2) == 0
    assert count(fetch_scalar, "reservations") == 1


def test_취소_이벤트를_다시_받아도_재고_이중_복구_없음(session, session_factory, room_type_id, fake, fetch_scalar):
    # ADR 0002 "취소 재수신 → 이중 복구 없음", sold 2에서 시작해 CHECK가 가리지 않게
    add_inventory(session, room_type_id, D1, total=2, sold=2)
    add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2)
    add_reservation(session, room_type_id, external_id="X2", check_in=D1, check_out=D2)
    fake.set("X1", ota(room_type_id, D1, D2, status="cancelled"))

    apply(session_factory, fake, "E2", event_type="cancelled")
    apply(session_factory, fake, "E3", event_type="cancelled")

    assert sold_of(fetch_scalar, room_type_id, D1) == 1
    assert reservation_of(session_factory).status == "cancelled"
    assert count(fetch_scalar, "channel_events") == 2


def test_날짜_변경이면_겹치는_날짜는_건드리지_않고_빠진_날짜_복구_추가된_날짜_차감(engine, session, session_factory, room_type_id, fake, fetch_scalar):
    # ADR 0002 "날짜 변경 → 상쇄 날짜 변화 없음", 결정 4단계 0이 아닌 날짜만 오름차순
    add_inventory_range(session, room_type_id, D1, nights=4, total=2)
    session.execute(text("UPDATE inventory SET sold = 1 WHERE stay_date IN (:a, :b)"), {"a": D1, "b": D2})
    session.commit()
    add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D3)
    fake.set("X1", ota(room_type_id, D2, D4))

    with capture_inventory_writes(engine) as written:
        apply(session_factory, fake, "E2", event_type="modified")

    assert sold_of(fetch_scalar, room_type_id, D1) == 0
    assert sold_of(fetch_scalar, room_type_id, D2) == 1
    assert sold_of(fetch_scalar, room_type_id, D3) == 1
    assert written == [D1, D3]


def test_박수가_늘면_늘어난_날짜만_차감(session, session_factory, room_type_id, fake, fetch_scalar):
    # ADR 0002 "박수 변경 → 늘어난 날짜만 차감"
    add_inventory(session, room_type_id, D1, total=2, sold=1)
    add_inventory(session, room_type_id, D2, total=2, sold=0)
    add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2)
    fake.set("X1", ota(room_type_id, D1, D3))

    apply(session_factory, fake, "E2", event_type="modified")

    assert sold_of(fetch_scalar, room_type_id, D1) == 1
    assert sold_of(fetch_scalar, room_type_id, D2) == 1
    assert reservation_of(session_factory).check_out == D3


def test_박수가_줄면_빠진_날짜만_복구(session, session_factory, room_type_id, fake, fetch_scalar):
    # 경계값 관점 여러 박
    add_inventory_range(session, room_type_id, D1, nights=2, total=2, sold=1)
    add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D3)
    fake.set("X1", ota(room_type_id, D1, D2))

    apply(session_factory, fake, "E2", event_type="modified")

    assert sold_of(fetch_scalar, room_type_id, D1) == 1
    assert sold_of(fetch_scalar, room_type_id, D2) == 0
    assert reservation_of(session_factory).check_out == D2


def test_OTA_내용이_PMS와_같으면_재고_갱신_없음(engine, session, session_factory, room_type_id, fake, fetch_scalar):
    # ADR 0002 결정 4단계 0이 아닌 날짜만 갱신
    add_inventory(session, room_type_id, D1, total=2, sold=1)
    add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2)
    fake.set("X1", ota(room_type_id, D1, D2))

    with capture_inventory_writes(engine) as written:
        result = apply(session_factory, fake, "E2", event_type="modified")

    assert result == outcome().APPLIED
    assert written == []
    assert sold_of(fetch_scalar, room_type_id, D1) == 1
    assert count(fetch_scalar, "channel_events") == 1


def test_체크아웃_날에_체크인하는_OTA_예약은_앞_예약과_겹치지_않음(session, session_factory, room_type_id, fake, fetch_scalar):
    # ADR 0002 경계값, 재고 1 경계 (sold == total은 overbooked 아님)
    add_inventory(session, room_type_id, D1, total=1, sold=1)
    add_inventory(session, room_type_id, D2, total=1, sold=0)
    add_app_reservation(session, room_type_id, D1, D2)
    fake.set("X1", ota(room_type_id, D2, D3))

    apply(session_factory, fake, "E1")

    assert reservation_of(session_factory).status == "confirmed"
    assert sold_of(fetch_scalar, room_type_id, D1) == 1
    assert sold_of(fetch_scalar, room_type_id, D2) == 1
    assert count(fetch_scalar, "ops_tasks") == 0


def test_OTA가_PMS_취소_예약을_확정으로_돌려주면_confirmed로_바뀌고_재고_차감(session, session_factory, room_type_id, fake, fetch_scalar):
    # 승인된 결정: 재활성은 OTA를 따름
    add_inventory(session, room_type_id, D1, total=2, sold=0)
    add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2, status="cancelled")
    fake.set("X1", ota(room_type_id, D1, D2))

    assert apply(session_factory, fake, "E3", event_type="modified") == outcome().APPLIED

    assert reservation_of(session_factory).status == "confirmed"
    assert sold_of(fetch_scalar, room_type_id, D1) == 1


def test_재고_행이_없는_날짜의_OTA_예약은_저장하고_total_0_행에_sold_증가(session, session_factory, room_type_id, fake, fetch_scalar):
    # 승인된 결정: 재고 행 없으면 total 0 행 생성 (오버부킹 판정은 ADR 0003 설계에서 확인)
    fake.set("X1", ota(room_type_id, D1, D2))

    apply(session_factory, fake, "E1")

    assert reservation_of(session_factory).status == "confirmed"
    assert sold_of(fetch_scalar, room_type_id, D1) == 1
    assert fetch_scalar(
        "SELECT total FROM inventory WHERE room_type_id = :rt AND stay_date = :d",
        {"rt": room_type_id, "d": D1},
    ) == 0


# 순서

def test_취소가_생성보다_먼저_도착하면_최종_cancelled이고_재고_변화_없음(session, session_factory, room_type_id, fake, fetch_scalar):
    # ADR 0002 순서 "취소가 생성보다 먼저 도착"
    add_inventory(session, room_type_id, D1, total=2)
    fake.set("X1", ota(room_type_id, D1, D2, status="cancelled"))

    first = apply(session_factory, fake, "E2", event_type="cancelled")
    assert sold_of(fetch_scalar, room_type_id, D1) == 0
    second = apply(session_factory, fake, "E1", event_type="created")

    assert (first, second) == (outcome().APPLIED, outcome().APPLIED)
    row = reservation_of(session_factory)
    assert (row.room_type_id, row.check_in, row.check_out, row.status) == (room_type_id, D1, D2, "cancelled")
    assert sold_of(fetch_scalar, room_type_id, D1) == 0
    assert count(fetch_scalar, "reservations") == 1
    assert count(fetch_scalar, "channel_events") == 2


def test_날짜_변경_2건이_뒤바뀌어_도착해도_최종_날짜는_OTA_현재_값(session, session_factory, room_type_id, fake, fetch_scalar):
    # ADR 0002 순서 "날짜 변경 2건 뒤바뀜"
    add_inventory_range(session, room_type_id, D1, nights=3, total=2)
    session.execute(text("UPDATE inventory SET sold = 1 WHERE stay_date = :d"), {"d": D1})
    session.commit()
    add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2)
    fake.set("X1", ota(room_type_id, D3, D4))

    apply(session_factory, fake, "E3", event_type="modified")
    apply(session_factory, fake, "E2", event_type="modified")

    row = reservation_of(session_factory)
    assert (row.check_in, row.check_out) == (D3, D4)
    assert sold_of(fetch_scalar, room_type_id, D1) == 0
    assert sold_of(fetch_scalar, room_type_id, D2) == 0
    assert sold_of(fetch_scalar, room_type_id, D3) == 1


def test_변경_webhook_1건이_빠져도_다음_webhook에서_OTA와_일치(session, session_factory, room_type_id, fake, fetch_scalar):
    # ADR 0002 순서 "변경 webhook 1건 누락 후 다음 webhook 수신"
    add_inventory_range(session, room_type_id, D1, nights=4, total=2)
    session.execute(text("UPDATE inventory SET sold = 1 WHERE stay_date = :d"), {"d": D1})
    session.commit()
    add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2)
    fake.set("X1", ota(room_type_id, D3, D5))

    apply(session_factory, fake, "E3", event_type="modified")

    row = reservation_of(session_factory)
    assert (row.check_in, row.check_out) == (D3, D5)
    assert sold_of(fetch_scalar, room_type_id, D1) == 0
    assert sold_of(fetch_scalar, room_type_id, D3) == 1
    assert sold_of(fetch_scalar, room_type_id, D4) == 1


# 실패·트랜잭션

def test_OTA와_PMS_모두_예약이_없으면_롤백하고_이벤트만_기록(session, session_factory, room_type_id, fake, fetch_scalar):
    # ADR 0002 실패 "OTA·PMS 모두 예약 없음", ADR 0004 롤백 후 기록은 별도 트랜잭션
    add_inventory(session, room_type_id, D1, total=2)
    fake.set("X1", None)

    first = apply(session_factory, fake, "E1")
    resent = apply(session_factory, fake, "E1")

    assert first == outcome().OTA_NOT_FOUND
    assert resent == outcome().DUPLICATE
    assert count(fetch_scalar, "reservations") == 0
    assert count(fetch_scalar, "channel_events") == 1
    assert sold_of(fetch_scalar, room_type_id, D1) == 0
    assert len(fake.calls) == 1


@pytest.mark.parametrize("pms_status, sold", [("confirmed", 1), ("overbooked", 2)])
def test_OTA에_없고_PMS에_확정_예약이_있으면_재고는_그대로_두고_대사_작업_생성(session, session_factory, room_type_id, fake, fetch_scalar, pms_status, sold):
    # ADR 0002 실패 "PMS에 확정 예약 있음", 승인된 결정: overbooked도 같은 처리
    add_inventory(session, room_type_id, D1, total=1, sold=sold)
    reservation_id = add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2, status=pms_status)
    fake.set("X1", None)

    assert apply(session_factory, fake, "E2", event_type="modified") == outcome().RECONCILE_MISMATCH

    assert reservation_of(session_factory).status == pms_status
    assert sold_of(fetch_scalar, room_type_id, D1) == sold
    assert fetch_scalar(
        "SELECT COUNT(*) FROM ops_tasks WHERE type = 'reconcile_mismatch' "
        "AND status = 'open' AND reservation_id = :id",
        {"id": reservation_id},
    ) == 1
    assert count(fetch_scalar, "ops_tasks") == 1
    assert count(fetch_scalar, "channel_events") == 1


def test_대사_작업이_열려_있으면_불일치를_다시_받아도_대사_작업_추가_없음(session, session_factory, room_type_id, fake, fetch_scalar):
    # 승인된 결정: 같은 예약에 open reconcile_mismatch 있으면 생략
    add_inventory(session, room_type_id, D1, total=1, sold=1)
    add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2)
    fake.set("X1", None)

    apply(session_factory, fake, "E2", event_type="modified")
    apply(session_factory, fake, "E3", event_type="modified")

    assert count(fetch_scalar, "ops_tasks") == 1
    assert count(fetch_scalar, "channel_events") == 2
    assert sold_of(fetch_scalar, room_type_id, D1) == 1


def test_끝난_대사_작업만_있으면_불일치_이벤트에_새_open_작업_생성(session, session_factory, room_type_id, fake, fetch_scalar):
    # 승인된 결정: 중복 판단은 open 건만, done 작업은 여러 건 허용
    add_inventory(session, room_type_id, D1, total=1, sold=1)
    reservation_id = add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2)
    add_ops_task(session, reservation_id, type_="reconcile_mismatch", status="done")
    fake.set("X1", None)

    assert apply(session_factory, fake, "E2", event_type="modified") == outcome().RECONCILE_MISMATCH

    assert fetch_scalar(
        "SELECT COUNT(*) FROM ops_tasks WHERE type = 'reconcile_mismatch' "
        "AND status = 'open' AND reservation_id = :id",
        {"id": reservation_id},
    ) == 1
    assert count(fetch_scalar, "ops_tasks") == 2


def test_OTA에_없고_PMS_예약이_cancelled면_이벤트만_기록하고_대사_작업_없음(session, session_factory, room_type_id, fake, fetch_scalar):
    # 승인된 결정: 이미 일치하는 상태
    add_inventory(session, room_type_id, D1, total=1, sold=0)
    add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2, status="cancelled")
    fake.set("X1", None)

    assert apply(session_factory, fake, "E3", event_type="cancelled") == outcome().OTA_NOT_FOUND

    assert reservation_of(session_factory).status == "cancelled"
    assert sold_of(fetch_scalar, room_type_id, D1) == 0
    assert count(fetch_scalar, "ops_tasks") == 0
    assert count(fetch_scalar, "channel_events") == 1


def test_재고_갱신_단계에서_실패하면_이벤트와_예약_모두_롤백(engine, session, session_factory, room_type_id, fake, fetch_scalar):
    # ADR 0004 "재고 갱신 단계 실패 → channel_events, 예약, ops_tasks 모두 없음"
    add_inventory_range(session, room_type_id, D1, nights=3, total=2)
    fake.set("X1", ota(room_type_id, D1, D4))

    with inject_db_error(engine, 1105, INVENTORY_WRITE, on_date=D2), pytest.raises(OperationalError):
        apply(session_factory, fake, "E1")

    assert count(fetch_scalar, "channel_events") == 0
    assert count(fetch_scalar, "reservations") == 0
    assert count(fetch_scalar, "ops_tasks") == 0
    for d in (D1, D2, D3):
        assert sold_of(fetch_scalar, room_type_id, d) == 0


@pytest.mark.parametrize("ota_status", ["pending", "overbooked", "foo"])
@pytest.mark.parametrize("pms_exists", [False, True], ids=["new_row", "existing_row"])
def test_OTA_상태가_confirmed_cancelled가_아니면_조회_실패로_보고_DB_변화_없음(session, session_factory, room_type_id, fake, fetch_scalar, ota_status, pms_exists):
    # 승인된 결정: 알 수 없는 OTA 상태는 OtaLookupError, 신규면 pending 행 없음
    from app.clients.ota import OtaLookupError

    add_inventory(session, room_type_id, D1, total=2, sold=1 if pms_exists else 0)
    if pms_exists:
        add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2)
    fake.set("X1", ota(room_type_id, D1, D2, status=ota_status))

    with pytest.raises(OtaLookupError):
        apply(session_factory, fake, "E2", event_type="modified")

    row = reservation_of(session_factory)
    if pms_exists:
        assert (row.room_type_id, row.check_in, row.check_out, row.status) == (room_type_id, D1, D2, "confirmed")
    else:
        assert row is None
    assert sold_of(fetch_scalar, room_type_id, D1) == (1 if pms_exists else 0)
    assert count(fetch_scalar, "channel_events") == 0
    assert count(fetch_scalar, "ops_tasks") == 0


def test_OTA_객실_타입이_바뀌면_재고와_예약은_그대로_두고_대사_작업_생성(session, session_factory, room_type_id, fake, fetch_scalar):
    # 승인된 결정: 객실 타입 변경은 자동 반영 안 함, reconcile_mismatch
    new_room_type_id = add_room_type(session, "deluxe")
    add_inventory(session, room_type_id, D1, total=1, sold=1)
    add_inventory(session, new_room_type_id, D1, total=2, sold=0)
    reservation_id = add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2)
    fake.set("X1", ota(new_room_type_id, D1, D2))

    assert apply(session_factory, fake, "E2", event_type="modified") == outcome().RECONCILE_MISMATCH

    row = reservation_of(session_factory)
    assert (row.room_type_id, row.check_in, row.check_out, row.status) == (room_type_id, D1, D2, "confirmed")
    assert sold_of(fetch_scalar, room_type_id, D1) == 1
    assert sold_of(fetch_scalar, new_room_type_id, D1) == 0
    assert fetch_scalar(
        "SELECT COUNT(*) FROM ops_tasks WHERE type = 'reconcile_mismatch' "
        "AND status = 'open' AND reservation_id = :id",
        {"id": reservation_id},
    ) == 1
    assert count(fetch_scalar, "ops_tasks") == 1
    assert count(fetch_scalar, "channel_events") == 1


def test_객실_타입_불일치_예약을_OTA가_취소하면_이전_객실_재고가_복구(session, session_factory, room_type_id, fake, fetch_scalar):
    # 상태 전이 관점: 새 객실 sold 0이라 잘못 복구하면 CHECK 3819
    new_room_type_id = add_room_type(session, "deluxe")
    add_inventory(session, room_type_id, D1, total=1, sold=1)
    add_inventory(session, new_room_type_id, D1, total=2, sold=0)
    add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2)
    fake.set("X1", ota(new_room_type_id, D1, D2), ota(new_room_type_id, D1, D2, status="cancelled"))

    apply(session_factory, fake, "E2", event_type="modified")
    apply(session_factory, fake, "E3", event_type="cancelled")

    assert reservation_of(session_factory).status == "cancelled"
    assert sold_of(fetch_scalar, room_type_id, D1) == 0
    assert sold_of(fetch_scalar, new_room_type_id, D1) == 0
    assert count(fetch_scalar, "channel_events") == 2


def test_PMS_취소_예약을_OTA가_다른_객실로_확정하면_대사_작업_없이_OTA_기준으로_반영(session, session_factory, room_type_id, fake, fetch_scalar):
    # 승인된 결정: cancelled 예약의 객실 변경은 대사 작업 없이 OTA 기준 반영
    new_room_type_id = add_room_type(session, "deluxe")
    add_inventory(session, room_type_id, D1, total=1, sold=0)
    add_inventory(session, new_room_type_id, D1, total=2, sold=0)
    add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2, status="cancelled")
    fake.set("X1", ota(new_room_type_id, D1, D2))

    assert apply(session_factory, fake, "E3", event_type="modified") == outcome().APPLIED

    row = reservation_of(session_factory)
    assert (row.room_type_id, row.status) == (new_room_type_id, "confirmed")
    assert sold_of(fetch_scalar, new_room_type_id, D1) == 1
    assert sold_of(fetch_scalar, room_type_id, D1) == 0
    assert count(fetch_scalar, "ops_tasks") == 0


@pytest.mark.parametrize("reason", ["ota_not_found", "room_type_changed"])
def test_대사_작업_상세에_event_id와_사유가_남음(session, session_factory, room_type_id, fake, fetch_scalar, reason):
    # 승인된 결정: ops_tasks.detail에 event_id, reason
    new_room_type_id = add_room_type(session, "deluxe")
    add_inventory(session, room_type_id, D1, total=1, sold=1)
    add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2)
    fake.set("X1", None if reason == "ota_not_found" else ota(new_room_type_id, D1, D2))

    apply(session_factory, fake, "E2", event_type="modified")

    assert fetch_scalar(
        "SELECT JSON_UNQUOTE(JSON_EXTRACT(detail, '$.event_id')) FROM ops_tasks "
        "WHERE type = 'reconcile_mismatch'"
    ) == "E2"
    assert fetch_scalar(
        "SELECT JSON_UNQUOTE(JSON_EXTRACT(detail, '$.reason')) FROM ops_tasks "
        "WHERE type = 'reconcile_mismatch'"
    ) == reason


# 동시성

def test_같은_예약_생성_webhook_20건이_동시에_와도_예약_1행_재고는_1만_차감(session, session_factory, room_type_id, fake, run_concurrently, fetch_scalar):
    # ADR 0002 동시성·멱등, 승인된 결정: 1213도 실패로 봄
    add_inventory(session, room_type_id, D1, total=5)
    fake.set("X1", ota(room_type_id, D1, D2))

    results = run_concurrently(20, lambda i: apply(session_factory, fake, f"E{i}"))

    assert unexpected(results, outcome().APPLIED) == []
    assert count(fetch_scalar, "reservations") == 1
    assert sold_of(fetch_scalar, room_type_id, D1) == 1
    assert count(fetch_scalar, "channel_events") == 20


def test_서로_다른_예약_webhook_50건이_동시에_와도_재전송_포함_전부_반영(session, session_factory, room_type_id, fake, run_concurrently, fetch_scalar):
    # ADR 0002 "서로 다른 예약 webhook 동시 50건 → 재전송 포함 전부 반영"
    add_inventory_range(session, room_type_id, D1, nights=4, total=100)
    ranges = [(D1, D3), (D2, D4), (D1, D4), (D3, D5)]
    for i in range(50):
        fake.set(f"X{i}", ota(room_type_id, *ranges[i % 4], external_id=f"X{i}"))

    def send(i):
        return apply(session_factory, fake, f"E{i}", external_id=f"X{i}")

    results = run_concurrently(50, send)
    for i, result in enumerate(results):
        for _ in range(3):
            if not (isinstance(result, OperationalError) and result.orig.args[0] in RETRYABLE):
                break
            try:
                result = send(i)
            except OperationalError as exc:
                result = exc
        results[i] = result

    assert unexpected(results, outcome().APPLIED) == []
    assert fetch_scalar("SELECT COUNT(*) FROM reservations WHERE status = 'confirmed'") == 50
    assert count(fetch_scalar, "channel_events") == 50
    for d in (D1, D2, D3, D4):
        assert sold_of(fetch_scalar, room_type_id, d) == covering(fetch_scalar, room_type_id, d)


def test_같은_이벤트_20건이_동시에_와도_이벤트_1행_예약_1건_OTA_조회_1회(session, session_factory, room_type_id, fake, run_concurrently, fetch_scalar):
    # ADR 0004 중복 "같은 이벤트 동시 20건"
    add_inventory(session, room_type_id, D1, total=5)
    fake.set("X1", ota(room_type_id, D1, D2))

    results = run_concurrently(20, lambda i: apply(session_factory, fake, "E1"))

    assert results.count(outcome().APPLIED) == 1
    assert results.count(outcome().DUPLICATE) == 19
    assert count(fetch_scalar, "channel_events") == 1
    assert count(fetch_scalar, "reservations") == 1
    assert sold_of(fetch_scalar, room_type_id, D1) == 1
    assert len(fake.calls) == 1


def test_첫_요청이_롤백되면_대기하던_같은_이벤트가_이어서_반영(session, session_factory, room_type_id, fake, fetch_scalar):
    # ADR 0004 "첫 요청 롤백 중 대기하던 같은 이벤트 → 이어서 반영"
    from app.clients.ota import OtaLookupError

    add_inventory(session, room_type_id, D1, total=5)
    fake.set("X1", lookup_error(), ota(room_type_id, D1, D2))
    entered = threading.Event()

    def on_fetch(index):
        if index == 0:
            entered.set()
            # 두 번째 요청이 channel_events UNIQUE 대기에 들어갈 시간
            time.sleep(1)

    fake.on_fetch = on_fetch
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(apply, session_factory, fake, "E1")
        assert entered.wait(10)
        second = pool.submit(apply, session_factory, fake, "E1")
        first_error = first.exception(timeout=60)
        second_result = second.result(timeout=60)

    assert isinstance(first_error, OtaLookupError)
    assert second_result == outcome().APPLIED
    assert count(fetch_scalar, "channel_events") == 1
    assert reservation_of(session_factory).status == "confirmed"
    assert sold_of(fetch_scalar, room_type_id, D1) == 1
    assert len(fake.calls) == 2


def test_조회가_지연되는_동안_OTA_상태가_바뀌면_최종_상태는_최신_값(session, session_factory, room_type_id, fake, fetch_scalar):
    # ADR 0002 순서 "조회 지연 중 OTA 상태 변경 → 최종 상태가 최신 값"
    add_inventory(session, room_type_id, D1, total=5)
    fake.set("X1", ota(room_type_id, D1, D2))
    entered, release = threading.Event(), threading.Event()
    seen_by_second = []

    def on_fetch(index):
        if index == 0:
            entered.set()
            release.wait(10)
        else:
            # 두 번째 조회 시점에 첫 요청이 이미 커밋됐는지
            seen_by_second.append(reservation_of(session_factory).status)

    fake.on_fetch = on_fetch
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(apply, session_factory, fake, "E1")
        assert entered.wait(10)
        fake.set("X1", ota(room_type_id, D1, D2, status="cancelled"))
        second = pool.submit(apply, session_factory, fake, "E2", "X1", "cancelled")
        # 두 번째 요청이 예약 행 락 대기에 들어갈 시간
        wait([second], timeout=1)
        release.set()
        results = [first.result(timeout=60), second.result(timeout=60)]

    assert results == [outcome().APPLIED, outcome().APPLIED]
    assert seen_by_second == ["confirmed"]
    assert reservation_of(session_factory).status == "cancelled"
    assert sold_of(fetch_scalar, room_type_id, D1) == 0
    assert len(fake.calls) == 2


def test_같은_예약_취소_webhook_5건이_동시에_와도_재고는_1회만_복구(session, session_factory, room_type_id, fake, run_concurrently, fetch_scalar):
    # 동시성 관점: 같은 행, 같은 전이 반복
    add_inventory(session, room_type_id, D1, total=2, sold=2)
    add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2)
    add_reservation(session, room_type_id, external_id="X2", check_in=D1, check_out=D2)
    fake.set("X1", ota(room_type_id, D1, D2, status="cancelled"))

    results = run_concurrently(5, lambda i: apply(session_factory, fake, f"E{i}", event_type="cancelled"))

    assert unexpected(results, outcome().APPLIED) == []
    assert sold_of(fetch_scalar, room_type_id, D1) == 1
    assert reservation_of(session_factory).status == "cancelled"


def test_날짜가_겹치는_예약들이_서로_날짜를_맞바꿔도_데드락_없음(session, session_factory, room_type_id, fake, run_concurrently, fetch_scalar):
    # ADR 0002 결정 4단계 오름차순, 동시성 관점
    add_inventory_range(session, room_type_id, D1, nights=4, total=50)
    session.execute(text("UPDATE inventory SET sold = 10 WHERE stay_date IN (:a, :c)"), {"a": D1, "c": D3})
    session.execute(text("UPDATE inventory SET sold = 20 WHERE stay_date = :b"), {"b": D2})
    session.commit()
    for i in range(10):
        add_reservation(session, room_type_id, external_id=f"A{i}", check_in=D1, check_out=D3)
        add_reservation(session, room_type_id, external_id=f"B{i}", check_in=D2, check_out=D4)
        fake.set(f"A{i}", ota(room_type_id, D2, D4, external_id=f"A{i}"))
        fake.set(f"B{i}", ota(room_type_id, D1, D3, external_id=f"B{i}"))
    targets = [f"{p}{i}" for i in range(10) for p in ("A", "B")]

    results = run_concurrently(20, lambda i: apply(session_factory, fake, f"E{i}", targets[i], "modified"))

    assert unexpected(results, outcome().APPLIED) == []
    for d in (D1, D2, D3, D4):
        assert sold_of(fetch_scalar, room_type_id, d) == covering(fetch_scalar, room_type_id, d)


@pytest.mark.parametrize("pms_exists", [True, False], ids=["existing_row", "new_row"])
def test_OTA_이벤트_반영과_자체_앱_예약이_겹쳐도_데드락_없이_처리(session, session_factory, room_type_id, fake, fetch_scalar, pms_exists):
    # OTA 조회 중 겹치는 날짜 자체 앱 예약이 와도 둘 다 완료, 재고 합 일치
    add_inventory(session, room_type_id, D1, total=5, sold=1)
    add_inventory(session, room_type_id, D2, total=5, sold=1 if pms_exists else 0)
    add_app_reservation(session, room_type_id, D1, D2)
    if pms_exists:
        add_reservation(session, room_type_id, external_id="X1", check_in=D2, check_out=D3)
    fake.set("X1", ota(room_type_id, D1, D2))
    entered, release = threading.Event(), threading.Event()

    def on_fetch(index):
        entered.set()
        release.wait(10)

    fake.on_fetch = on_fetch

    def book():
        with session_factory() as s:
            return create_reservation(s, ReservationRequest(room_type_id, D1, D2))

    with ThreadPoolExecutor(max_workers=2) as pool:
        ota_apply = pool.submit(apply, session_factory, fake, "E1")
        assert entered.wait(10)
        app_booking = pool.submit(book)
        # 자체 앱이 락을 잡거나 대기에 들어갈 시간 (PROCESS 권한 없어 락 대기 조회 불가)
        wait([app_booking], timeout=1)
        release.set()
        ota_result = ota_apply.exception(timeout=60) or ota_apply.result()
        app_result = app_booking.exception(timeout=60) or app_booking.result()

    assert ota_result == outcome().APPLIED
    assert isinstance(app_result, int) and not isinstance(app_result, bool)
    assert sold_of(fetch_scalar, room_type_id, D1) == 3
    assert sold_of(fetch_scalar, room_type_id, D2) == 0


def test_기존_OTA_예약_조회_중에도_관계없는_예약은_기다리지_않음(session, session_factory, room_type_id, fake, fetch_scalar):
    # ADR 0002 결정 2단계: 기존 행은 ODKU 없이 잠금, 예약 테이블 INSERT 막지 않음
    other_room_type_id = add_room_type(session, "deluxe")
    add_inventory(session, room_type_id, D1, total=5, sold=1)
    add_inventory(session, other_room_type_id, D3, total=5, sold=0)
    add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2)
    fake.set("X1", ota(room_type_id, D1, D2))
    fake.set("Y1", ota(other_room_type_id, D3, D4, external_id="Y1"))
    entered, release = threading.Event(), threading.Event()

    def on_fetch(index):
        if index == 0:
            entered.set()
            release.wait(30)

    fake.on_fetch = on_fetch

    def book():
        with session_factory() as s:
            return create_reservation(s, ReservationRequest(other_room_type_id, D3, D4))

    with ThreadPoolExecutor(max_workers=3) as pool:
        try:
            held = pool.submit(apply, session_factory, fake, "E1", "X1", "modified")
            assert entered.wait(10)
            app_booking = pool.submit(book)
            new_ota = pool.submit(apply, session_factory, fake, "E2", "Y1", "created")
            # X1 조회를 잡고 있는 동안 완료돼야 함
            _, not_done = wait([app_booking, new_ota], timeout=2)
            blocked = [name for name, f in (("app", app_booking), ("ota_new", new_ota)) if f in not_done]
        finally:
            release.set()
        results = [held.result(timeout=60), app_booking.result(timeout=60), new_ota.result(timeout=60)]

    assert blocked == []
    assert results[0] == outcome().APPLIED
    assert results[2] == outcome().APPLIED
    assert sold_of(fetch_scalar, other_room_type_id, D3) == 2
    assert sold_of(fetch_scalar, room_type_id, D1) == 1


def test_서로_다른_예약_대사_작업이_동시에_생겨도_데드락_없이_전부_생성(engine, session, session_factory, room_type_id, fake, run_concurrently, fetch_scalar):
    # 리뷰 지적: 없는 ops_tasks 행 FOR UPDATE gap 잠금 + INSERT 엇갈림이면 1213
    n = 5
    add_inventory(session, room_type_id, D1, total=10, sold=n)
    for i in range(n):
        add_reservation(session, room_type_id, external_id=f"X{i}", check_in=D1, check_out=D2)
    # fake 미설정 외부 ID는 전부 404
    insert_barrier = threading.Barrier(n, timeout=5)

    def hold_before_insert(conn, cursor, statement, params, context, executemany):
        # 모든 스레드가 존재 확인을 마친 뒤 INSERT하도록 엇갈림 확정
        if re.match(r"\s*INSERT INTO ops_tasks", statement):
            try:
                insert_barrier.wait()
            except threading.BrokenBarrierError:
                pass

    event.listen(engine, "before_cursor_execute", hold_before_insert)
    try:
        results = run_concurrently(n, lambda i: apply(session_factory, fake, f"E{i}", f"X{i}", "modified"))
    finally:
        event.remove(engine, "before_cursor_execute", hold_before_insert)

    assert unexpected(results, outcome().RECONCILE_MISMATCH) == []
    assert fetch_scalar(
        "SELECT COUNT(*) FROM ops_tasks WHERE type = 'reconcile_mismatch' AND status = 'open'"
    ) == n
    assert count(fetch_scalar, "channel_events") == n
    assert sold_of(fetch_scalar, room_type_id, D1) == n


def apply_held_before_reservation_lock(engine, session_factory, fake, event_id, while_held):
    # 이벤트 기록·잠금 없는 존재 확인 후 예약 행 FOR UPDATE 직전에 멈춘 동안 while_held 실행
    paused, release = threading.Event(), threading.Event()
    held_thread = []

    def hold_before_lock(conn, cursor, statement, params, context, executemany):
        # 멈출 스레드만, 1회 대기
        if held_thread and threading.get_ident() == held_thread[0] and not paused.is_set():
            if RESERVATION_LOCK.search(statement):
                paused.set()
                release.wait(10)

    def apply_held():
        held_thread.append(threading.get_ident())
        return apply(session_factory, fake, event_id, event_type="modified")

    event.listen(engine, "before_cursor_execute", hold_before_lock)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            held = pool.submit(apply_held)
            try:
                assert paused.wait(10)
                during = while_held()
            finally:
                release.set()
            return during, held.exception(timeout=60) or held.result()
    finally:
        event.remove(engine, "before_cursor_execute", hold_before_lock)


def reconcile_tasks(fetch_scalar, reservation_id, status="open"):
    return fetch_scalar(
        "SELECT COUNT(*) FROM ops_tasks WHERE type = 'reconcile_mismatch' "
        "AND status = :st AND reservation_id = :id",
        {"st": status, "id": reservation_id},
    )


def test_같은_예약_읽기_시점이_엇갈려도_대사_작업은_1건(engine, session, session_factory, room_type_id, fake, fetch_scalar):
    # 승인된 결정: 잠금 없는 존재 확인에서 스냅샷 고정, 앞선 커밋이 안 보여도 UNIQUE로 1건
    add_inventory(session, room_type_id, D1, total=1, sold=1)
    reservation_id = add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2)
    # fake 미설정 외부 ID는 404

    first, second = apply_held_before_reservation_lock(
        engine, session_factory, fake, "E1",
        lambda: apply(session_factory, fake, "E2", event_type="modified"),
    )

    assert [first, second] == [outcome().RECONCILE_MISMATCH, outcome().RECONCILE_MISMATCH]
    assert reconcile_tasks(fetch_scalar, reservation_id) == 1
    assert count(fetch_scalar, "channel_events") == 2


def test_예약_행_잠금_대기_중_운영자가_대사_작업을_끝내면_새_대사_작업_생성(engine, session, session_factory, room_type_id, fake, fetch_scalar):
    # 리뷰 지적: 사전 SELECT는 스냅샷이라 done 커밋이 안 보여 새 open 작업 누락
    add_inventory(session, room_type_id, D1, total=1, sold=1)
    reservation_id = add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2)
    add_ops_task(session, reservation_id, type_="reconcile_mismatch", status="open")
    # fake 미설정 외부 ID는 404

    def close_task():
        # 운영자 처리: 별도 세션에서 open → done 커밋
        with session_factory() as s:
            s.execute(
                text(
                    "UPDATE ops_tasks SET status = 'done' WHERE type = 'reconcile_mismatch' "
                    "AND status = 'open' AND reservation_id = :id"
                ),
                {"id": reservation_id},
            )
            s.commit()

    _, result = apply_held_before_reservation_lock(engine, session_factory, fake, "E1", close_task)

    assert result == outcome().RECONCILE_MISMATCH
    assert reconcile_tasks(fetch_scalar, reservation_id) == 1
    assert reconcile_tasks(fetch_scalar, reservation_id, status="done") == 1
