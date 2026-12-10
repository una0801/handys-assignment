"""OTA 오버부킹 판정·상태 유지·알림: ADR 0003"""
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from sqlalchemy.exc import OperationalError

from app.services.booking import ReservationRequest, SoldOutError, create_reservation
from tests.fakes import (
    INVENTORY_WRITE,
    OPS_TASK_INSERT,
    FakeNotifier,
    FakeOtaClient,
    capture_statements,
    inject_db_error,
    watch_statements,
)
from tests.helpers import (
    D1,
    D2,
    D3,
    D4,
    add_inventory,
    add_ops_task,
    add_reservation,
    add_room_type,
    apply,
    count,
    ota,
    reservation_of,
    retry_retryable,
    sold_of,
)


@pytest.fixture
def fake():
    return FakeOtaClient()


@pytest.fixture
def notifier():
    return FakeNotifier()


def overbooking_tasks(fetch_scalar, reservation_id, status="open"):
    return fetch_scalar(
        "SELECT COUNT(*) FROM ops_tasks WHERE type = 'overbooking' "
        "AND status = :st AND reservation_id = :id",
        {"st": status, "id": reservation_id},
    )


def overbooking_detail(fetch_scalar, reservation_id):
    # open 작업의 detail, text() 조회라 JSON 문자열로 옴
    detail = fetch_scalar(
        "SELECT detail FROM ops_tasks WHERE type = 'overbooking' "
        "AND status = 'open' AND reservation_id = :id",
        {"id": reservation_id},
    )
    return json.loads(detail) if isinstance(detail, str) else detail


def shortage(stay_date, short):
    return {"stay_date": stay_date.isoformat(), "short": short}


# 판정

def test_재고가_없는_날짜에_OTA_생성이_오면_예약을_저장하고_overbooked와_운영_작업_1건(session, session_factory, room_type_id, fake, notifier, fetch_scalar):
    # ADR 0003 확인 방법 "재고 0에서 OTA 생성 webhook"
    add_inventory(session, room_type_id, D1, total=1, sold=1)
    add_reservation(session, room_type_id, external_id="X0", check_in=D1, check_out=D2)
    fake.set("X1", ota(room_type_id, D1, D2))

    apply(session_factory, fake, "E1", notifier=notifier)

    row = reservation_of(session_factory)
    assert row.status == "overbooked"
    assert sold_of(fetch_scalar, room_type_id, D1) == 2
    assert overbooking_tasks(fetch_scalar, row.id) == 1
    assert count(fetch_scalar, "ops_tasks") == 1
    assert overbooking_detail(fetch_scalar, row.id) == {"event_id": "E1", "shortages": [shortage(D1, 1)]}


def test_여러_박_중_하루만_부족하면_부족한_날짜만_기록(session, session_factory, room_type_id, fake, notifier, fetch_scalar):
    # ADR 0003 확인 방법 "여러 박 중 하루만 부족", 부수효과: 다른 객실 타입 불변
    other_room_type_id = add_room_type(session, "deluxe")
    add_inventory(session, room_type_id, D1, total=2, sold=0)
    add_inventory(session, room_type_id, D2, total=1, sold=1)
    add_inventory(session, room_type_id, D3, total=2, sold=0)
    add_inventory(session, other_room_type_id, D2, total=1, sold=0)
    fake.set("X1", ota(room_type_id, D1, D4))

    apply(session_factory, fake, "E1", notifier=notifier)

    row = reservation_of(session_factory)
    assert row.status == "overbooked"
    assert [sold_of(fetch_scalar, room_type_id, d) for d in (D1, D2, D3)] == [1, 2, 1]
    assert overbooking_detail(fetch_scalar, row.id)["shortages"] == [shortage(D2, 1)]
    assert sold_of(fetch_scalar, other_room_type_id, D2) == 0


def test_OTA_반영_후_sold가_total과_같으면_confirmed이고_운영_작업_없음(session, session_factory, room_type_id, fake, notifier, fetch_scalar):
    # ADR 0003 판정 대상 "반영 후 sold == total → confirmed", 경계값
    add_inventory(session, room_type_id, D1, total=2, sold=1)
    fake.set("X1", ota(room_type_id, D1, D2))

    apply(session_factory, fake, "E1", notifier=notifier)

    assert reservation_of(session_factory).status == "confirmed"
    assert sold_of(fetch_scalar, room_type_id, D1) == 2
    assert count(fetch_scalar, "ops_tasks") == 0
    assert notifier.calls == []


def test_이미_초과된_날짜에_OTA_예약이_오면_부족_수는_sold에서_total을_뺀_값(session, session_factory, room_type_id, fake, notifier, fetch_scalar):
    # ADR 0003 결정 "부족 수(sold - total)", 경계값: 부족 2
    add_inventory(session, room_type_id, D1, total=1, sold=2)
    fake.set("X1", ota(room_type_id, D1, D2))

    apply(session_factory, fake, "E1", notifier=notifier)

    row = reservation_of(session_factory)
    assert sold_of(fetch_scalar, room_type_id, D1) == 3
    assert overbooking_detail(fetch_scalar, row.id)["shortages"] == [shortage(D1, 2)]


def test_체크아웃_날만_초과된_OTA_예약은_confirmed(session, session_factory, room_type_id, fake, notifier, fetch_scalar):
    # ADR 0003 판정 대상 "체크아웃 날만 초과 → confirmed"
    add_inventory(session, room_type_id, D1, total=2, sold=0)
    add_inventory(session, room_type_id, D2, total=2, sold=0)
    add_inventory(session, room_type_id, D3, total=1, sold=2)
    fake.set("X1", ota(room_type_id, D1, D3))

    apply(session_factory, fake, "E1", notifier=notifier)

    assert reservation_of(session_factory).status == "confirmed"
    assert count(fetch_scalar, "ops_tasks") == 0
    assert sold_of(fetch_scalar, room_type_id, D3) == 2


# 취소

def test_오버부킹_예약_취소_webhook이면_cancelled_숙박일_sold_1_감소_행_유지(session, session_factory, room_type_id, fake, notifier, fetch_scalar):
    # ADR 0003 확인 방법 "오버부킹 예약 취소 webhook"
    add_inventory(session, room_type_id, D1, total=1, sold=2)
    add_reservation(session, room_type_id, external_id="X0", check_in=D1, check_out=D2)
    add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2, status="overbooked")
    fake.set("X1", ota(room_type_id, D1, D2, status="cancelled"))

    apply(session_factory, fake, "E2", event_type="cancelled", notifier=notifier)

    assert reservation_of(session_factory).status == "cancelled"
    assert sold_of(fetch_scalar, room_type_id, D1) == 1
    assert count(fetch_scalar, "reservations") == 2


def test_오버부킹_예약_취소를_다시_받아도_sold_이중_감소_없음(session, session_factory, room_type_id, fake, notifier, fetch_scalar):
    # ADR 0003 확인 방법 "취소 재수신 → sold 이중 감소 없음, sold >= 0 유지"
    add_inventory(session, room_type_id, D1, total=1, sold=2)
    add_reservation(session, room_type_id, external_id="X0", check_in=D1, check_out=D2)
    add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2, status="overbooked")
    fake.set("X1", ota(room_type_id, D1, D2, status="cancelled"))

    apply(session_factory, fake, "E2", event_type="cancelled", notifier=notifier)
    apply(session_factory, fake, "E3", event_type="cancelled", notifier=notifier)

    assert reservation_of(session_factory).status == "cancelled"
    assert sold_of(fetch_scalar, room_type_id, D1) == 1
    assert count(fetch_scalar, "channel_events") == 2


def test_오버부킹_예약이_취소돼도_열린_운영_작업은_그대로(session, session_factory, room_type_id, fake, notifier, fetch_scalar):
    # ADR 0003 취소 "열린 작업은 자동으로 닫지 않음"
    add_inventory(session, room_type_id, D1, total=1, sold=2)
    add_reservation(session, room_type_id, external_id="X0", check_in=D1, check_out=D2)
    reservation_id = add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2, status="overbooked")
    add_ops_task(session, reservation_id)
    fake.set("X1", ota(room_type_id, D1, D2, status="cancelled"))

    apply(session_factory, fake, "E2", event_type="cancelled", notifier=notifier)

    assert reservation_of(session_factory).status == "cancelled"
    assert overbooking_tasks(fetch_scalar, reservation_id) == 1


# 상태 유지·전이

def test_다른_예약이_취소돼_sold가_total_이하가_돼도_overbooked_유지(session, session_factory, room_type_id, fake, notifier, fetch_scalar):
    # ADR 0003 상태 유지 "다른 예약 취소로 초과가 사라짐 → overbooked 유지"
    add_inventory(session, room_type_id, D1, total=1, sold=2)
    add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2)
    overbooked_id = add_reservation(session, room_type_id, external_id="X2", check_in=D1, check_out=D2, status="overbooked")
    add_ops_task(session, overbooked_id)
    fake.set("X1", ota(room_type_id, D1, D2, status="cancelled"))

    apply(session_factory, fake, "E3", event_type="cancelled", notifier=notifier)

    assert sold_of(fetch_scalar, room_type_id, D1) == 1
    assert reservation_of(session_factory, "X2").status == "overbooked"
    assert overbooking_tasks(fetch_scalar, overbooked_id) == 1


def test_날짜_변경으로_초과_날짜에_들어가면_confirmed에서_overbooked(session, session_factory, room_type_id, fake, notifier, fetch_scalar):
    # 관점: 변경 이벤트로 새 오버부킹, ADR 0003 "confirmed → overbooked만 시스템이 바꿈"
    add_inventory(session, room_type_id, D1, total=2, sold=1)
    add_inventory(session, room_type_id, D3, total=1, sold=1)
    reservation_id = add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2)
    fake.set("X1", ota(room_type_id, D3, D4))

    apply(session_factory, fake, "E2", event_type="modified", notifier=notifier)

    assert sold_of(fetch_scalar, room_type_id, D1) == 0
    assert sold_of(fetch_scalar, room_type_id, D3) == 2
    assert reservation_of(session_factory).status == "overbooked"
    assert overbooking_detail(fetch_scalar, reservation_id) == {"event_id": "E2", "shortages": [shortage(D3, 1)]}
    assert notifier.calls == [(reservation_id, [shortage(D3, 1)])]


def test_날짜를_늘려도_이번에_늘어난_날짜만_부족_판정(session, session_factory, room_type_id, fake, notifier, fetch_scalar):
    # ADR 0003 판정 대상 "날짜를 늘렸는데 원래 날짜만 초과 → confirmed 유지"
    add_inventory(session, room_type_id, D1, total=1, sold=2)
    add_inventory(session, room_type_id, D2, total=2, sold=0)
    reservation_id = add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2)
    add_reservation(session, room_type_id, external_id="X2", check_in=D1, check_out=D2, status="overbooked")
    fake.set("X1", ota(room_type_id, D1, D3))

    apply(session_factory, fake, "E2", event_type="modified", notifier=notifier)

    assert reservation_of(session_factory).status == "confirmed"
    assert sold_of(fetch_scalar, room_type_id, D1) == 2
    assert sold_of(fetch_scalar, room_type_id, D2) == 1
    assert overbooking_tasks(fetch_scalar, reservation_id) == 0
    assert count(fetch_scalar, "ops_tasks") == 0
    assert notifier.calls == []


def test_오버부킹_예약을_여유_날짜로_옮겨도_overbooked와_작업_유지(session, session_factory, room_type_id, fake, notifier, fetch_scalar):
    # ADR 0003 상태 유지 "날짜 변경으로 초과가 사라져도 유지 (재고는 OTA 값대로 이동)"
    add_inventory(session, room_type_id, D1, total=1, sold=2)
    add_inventory(session, room_type_id, D3, total=2, sold=0)
    add_reservation(session, room_type_id, external_id="X0", check_in=D1, check_out=D2)
    reservation_id = add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2, status="overbooked")
    add_ops_task(session, reservation_id)
    fake.set("X1", ota(room_type_id, D3, D4))

    apply(session_factory, fake, "E2", event_type="modified", notifier=notifier)

    row = reservation_of(session_factory)
    assert (row.check_in, row.check_out, row.status) == (D3, D4, "overbooked")
    assert sold_of(fetch_scalar, room_type_id, D1) == 1
    assert sold_of(fetch_scalar, room_type_id, D3) == 1
    assert overbooking_tasks(fetch_scalar, reservation_id) == 1
    assert notifier.calls == []


def test_오버부킹_이벤트를_같은_event_id로_재전송하면_변화_없고_알림_없음(session, session_factory, room_type_id, fake, notifier, fetch_scalar):
    # 관점: 같은 요청 반복, ADR 0003 "재전송에서 중복 알림 없음"
    add_inventory(session, room_type_id, D1, total=1, sold=1)
    fake.set("X1", ota(room_type_id, D1, D2))

    apply(session_factory, fake, "E1", notifier=notifier)
    apply(session_factory, fake, "E1", notifier=notifier)

    assert sold_of(fetch_scalar, room_type_id, D1) == 2
    assert count(fetch_scalar, "ops_tasks") == 1
    assert len(notifier.calls) == 1


def test_overbooked_예약에_내용_같은_변경이_오면_상태_유지_작업_중복_없음(session, session_factory, room_type_id, fake, notifier, fetch_scalar):
    # ADR 0003 상태 유지 "overbooked 예약에 OTA confirmed 재수신 → overbooked, 작업 1건"
    add_inventory(session, room_type_id, D1, total=1, sold=2)
    add_reservation(session, room_type_id, external_id="X0", check_in=D1, check_out=D2)
    reservation_id = add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2, status="overbooked")
    add_ops_task(session, reservation_id)
    fake.set("X1", ota(room_type_id, D1, D2))

    apply(session_factory, fake, "E2", event_type="modified", notifier=notifier)

    assert reservation_of(session_factory).status == "overbooked"
    assert sold_of(fetch_scalar, room_type_id, D1) == 2
    assert count(fetch_scalar, "ops_tasks") == 1
    assert notifier.calls == []


def test_overbooked_예약이_다른_초과_날짜로_옮겨도_열린_작업은_1건(session, session_factory, room_type_id, fake, notifier, fetch_scalar):
    # ADR 0003 "이미 열린 오버부킹 작업이 있으면 새로 만들지 않고 detail도 그대로"
    add_inventory(session, room_type_id, D1, total=1, sold=1)
    add_inventory(session, room_type_id, D3, total=1, sold=1)
    add_reservation(session, room_type_id, external_id="X0", check_in=D1, check_out=D2)
    add_reservation(session, room_type_id, external_id="X2", check_in=D3, check_out=D4)
    fake.set("X1", ota(room_type_id, D1, D2), ota(room_type_id, D3, D4))

    apply(session_factory, fake, "E1", notifier=notifier)
    apply(session_factory, fake, "E2", event_type="modified", notifier=notifier)

    row = reservation_of(session_factory)
    assert (row.check_in, row.status) == (D3, "overbooked")
    assert sold_of(fetch_scalar, room_type_id, D1) == 1
    assert sold_of(fetch_scalar, room_type_id, D3) == 2
    assert overbooking_tasks(fetch_scalar, row.id) == 1
    assert overbooking_detail(fetch_scalar, row.id) == {"event_id": "E1", "shortages": [shortage(D1, 1)]}
    assert len(notifier.calls) == 1


def test_운영자가_작업을_끝낸_뒤_다시_초과되면_새_open_작업_생성(session, session_factory, room_type_id, fake, notifier, fetch_scalar):
    # 관점: 상태 전이 cancelled → 재확정, 끝난 작업은 UNIQUE 대상 아님
    add_inventory(session, room_type_id, D1, total=1, sold=1)
    add_reservation(session, room_type_id, external_id="X0", check_in=D1, check_out=D2)
    reservation_id = add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2, status="cancelled")
    add_ops_task(session, reservation_id, status="done")
    fake.set("X1", ota(room_type_id, D1, D2))

    apply(session_factory, fake, "E3", event_type="modified", notifier=notifier)

    assert reservation_of(session_factory).status == "overbooked"
    assert sold_of(fetch_scalar, room_type_id, D1) == 2
    assert overbooking_tasks(fetch_scalar, reservation_id, status="done") == 1
    assert overbooking_tasks(fetch_scalar, reservation_id, status="open") == 1
    assert len(notifier.calls) == 1


# 동시성

def test_마지막_1실에_OTA_예약_2건이_동시에_오면_정확히_1건만_overbooked(session, session_factory, room_type_id, fake, notifier, run_concurrently, fetch_scalar):
    # ADR 0003 동시성 "마지막 1실에 OTA 2건 동시 → overbooked 1건, 작업 1건, 알림 1회"
    add_inventory(session, room_type_id, D1, total=1, sold=0)
    for i in range(2):
        fake.set(f"X{i}", ota(room_type_id, D1, D2, external_id=f"X{i}"))

    def send(i):
        return apply(session_factory, fake, f"E{i}", external_id=f"X{i}", notifier=notifier)

    results = retry_retryable(run_concurrently(2, send), send)

    assert [r for r in results if isinstance(r, Exception)] == []
    assert sold_of(fetch_scalar, room_type_id, D1) == 2
    assert fetch_scalar("SELECT COUNT(*) FROM reservations WHERE status = 'confirmed'") == 1
    overbooked_id = fetch_scalar("SELECT id FROM reservations WHERE status = 'overbooked'")
    assert overbooking_tasks(fetch_scalar, overbooked_id) == 1
    assert count(fetch_scalar, "ops_tasks") == 1
    assert [call[0] for call in notifier.calls] == [overbooked_id]


def test_서로_다른_예약_오버부킹_작업이_동시에_생겨도_데드락_없이_전부_생성(session, session_factory, room_type_id, fake, notifier, run_concurrently, fetch_scalar):
    # 관점: ops_tasks 동시 INSERT, ADR 0002 "대사 작업 INSERT는 마지막 SQL" 규칙을 오버부킹 작업에도 적용
    n = 10
    add_inventory(session, room_type_id, D1, total=0, sold=0)
    for i in range(n):
        fake.set(f"X{i}", ota(room_type_id, D1, D2, external_id=f"X{i}"))

    def send(i):
        return apply(session_factory, fake, f"E{i}", external_id=f"X{i}", notifier=notifier)

    results = retry_retryable(run_concurrently(n, send), send)

    assert [r for r in results if isinstance(r, Exception)] == []
    assert fetch_scalar("SELECT COUNT(*) FROM reservations WHERE status = 'overbooked'") == n
    assert fetch_scalar("SELECT COUNT(*) FROM ops_tasks WHERE type = 'overbooking' AND status = 'open'") == n
    assert sold_of(fetch_scalar, room_type_id, D1) == n
    assert len(notifier.calls) == n


# 롤백·알림

def test_오버부킹_작업_저장이_실패하면_전부_롤백되고_알림_없음(engine, session, session_factory, room_type_id, fake, notifier, fetch_scalar):
    # ADR 0003 확인 방법 "롤백 시 notifier 호출 없음", ADR 0004 한 트랜잭션
    add_inventory(session, room_type_id, D1, total=1, sold=1)
    fake.set("X1", ota(room_type_id, D1, D2))

    with inject_db_error(engine, 1105, OPS_TASK_INSERT), pytest.raises(OperationalError):
        apply(session_factory, fake, "E1", notifier=notifier)

    assert count(fetch_scalar, "channel_events") == 0
    assert count(fetch_scalar, "reservations") == 0
    assert count(fetch_scalar, "ops_tasks") == 0
    assert sold_of(fetch_scalar, room_type_id, D1) == 1
    assert notifier.calls == []


def test_오버부킹_롤백_후_재전송하면_정상_반영되고_알림_1회(engine, session, session_factory, room_type_id, fake, notifier, fetch_scalar):
    # 관점: 실패 후 재전송
    add_inventory(session, room_type_id, D1, total=1, sold=1)
    fake.set("X1", ota(room_type_id, D1, D2))

    with inject_db_error(engine, 1105, OPS_TASK_INSERT), pytest.raises(OperationalError):
        apply(session_factory, fake, "E1", notifier=notifier)
    apply(session_factory, fake, "E1", notifier=notifier)

    row = reservation_of(session_factory)
    assert row.status == "overbooked"
    assert sold_of(fetch_scalar, room_type_id, D1) == 2
    assert overbooking_tasks(fetch_scalar, row.id) == 1
    assert [call[0] for call in notifier.calls] == [row.id]


def test_오버부킹_커밋_후_notifier_1회_호출(session, session_factory, room_type_id, fake, fetch_scalar):
    # ADR 0003 확인 방법 "오버부킹 커밋 후 notifier 1회 호출", 호출 시점에 새 세션으로 커밋 여부 확인
    add_inventory(session, room_type_id, D1, total=1, sold=1)
    fake.set("X1", ota(room_type_id, D1, D2))
    seen = []

    def on_notify(reservation_id, shortages):
        seen.append((
            fetch_scalar("SELECT status FROM reservations WHERE id = :id", {"id": reservation_id}),
            overbooking_tasks(fetch_scalar, reservation_id),
        ))

    notifier = FakeNotifier(on_notify=on_notify)

    apply(session_factory, fake, "E1", notifier=notifier)

    row = reservation_of(session_factory)
    assert notifier.calls == [(row.id, [shortage(D1, 1)])]
    assert seen == [("overbooked", 1)]


def test_대사_작업만_생기면_notifier_호출_없음(session, session_factory, room_type_id, fake, notifier, fetch_scalar):
    # 관점: 부수효과 알림 횟수, ADR 0003 "overbooked로 바뀐 경우에만 호출"
    add_inventory(session, room_type_id, D1, total=1, sold=1)
    add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2)
    fake.set("X1", None)

    apply(session_factory, fake, "E2", event_type="modified", notifier=notifier)

    assert fetch_scalar("SELECT COUNT(*) FROM ops_tasks WHERE type = 'reconcile_mismatch'") == 1
    assert notifier.calls == []


# 리뷰 보강

def test_오버부킹_반영에서_운영_작업_INSERT_뒤에_다른_SQL_없음(engine, session, session_factory, room_type_id, fake, notifier):
    # ADR 0002 제약 "작업 INSERT는 트랜잭션의 마지막 SQL", 오버부킹 작업에도 적용
    add_inventory(session, room_type_id, D1, total=1, sold=1)
    fake.set("X1", ota(room_type_id, D1, D2))

    with capture_statements(engine) as statements:
        apply(session_factory, fake, "E1", notifier=notifier)

    inserts = [i for i, statement in enumerate(statements) if OPS_TASK_INSERT.search(statement)]
    assert len(inserts) == 1
    assert statements[inserts[0] + 1] == "COMMIT"
    assert reservation_of(session_factory).status == "overbooked"


def test_취소_예약을_OTA가_다른_객실_타입으로_재확정하면_새_객실_기준으로_overbooked(session, session_factory, room_type_id, fake, notifier, fetch_scalar):
    # 관점: 상태 전이 cancelled → 재확정 + 객실 변경, 판정은 새 객실 재고 기준
    new_room_type_id = add_room_type(session, "deluxe")
    add_inventory(session, room_type_id, D1, total=1, sold=0)
    add_inventory(session, new_room_type_id, D1, total=1, sold=1)
    reservation_id = add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2, status="cancelled")
    fake.set("X1", ota(new_room_type_id, D1, D2))

    apply(session_factory, fake, "E3", event_type="modified", notifier=notifier)

    row = reservation_of(session_factory)
    assert (row.room_type_id, row.status) == (new_room_type_id, "overbooked")
    assert sold_of(fetch_scalar, new_room_type_id, D1) == 2
    assert sold_of(fetch_scalar, room_type_id, D1) == 0
    assert overbooking_detail(fetch_scalar, reservation_id)["shortages"] == [shortage(D1, 1)]
    assert notifier.calls == [(reservation_id, [shortage(D1, 1)])]


def run_pair(ota_side, app_side):
    # OTA 반영과 자체 앱 예약을 각자 스레드·세션에서 실행, 예외는 결과로 반환
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(ota_side), pool.submit(app_side)]
        return [f.exception(timeout=60) or f.result() for f in futures]


@pytest.mark.parametrize("nights", [1, 2], ids=["1박", "2박"])
def test_마지막_1실에_자체_앱이_먼저_커밋하면_OTA는_overbooked(session, session_factory, room_type_id, fake, notifier, fetch_scalar, nights):
    # 관점: 겹치는 날짜 동시 예약 (앱 먼저), 가짜 OTA 조회가 앱 커밋을 기다려 순서 고정
    stay = [D1 + timedelta(days=i) for i in range(nights)]
    for d in stay:
        add_inventory(session, room_type_id, d, total=1, sold=0)
    fake.set("X1", ota(room_type_id, D1, D1 + timedelta(days=nights)))
    app_committed = threading.Event()
    waited = []
    fake.on_fetch = lambda index: waited.append(app_committed.wait(10))

    def book():
        try:
            with session_factory() as s:
                return create_reservation(s, ReservationRequest(room_type_id, D1, D1 + timedelta(days=nights)))
        finally:
            app_committed.set()

    ota_result, app_result = run_pair(lambda: apply(session_factory, fake, "E1", notifier=notifier), book)

    assert waited == [True]
    assert not isinstance(ota_result, Exception)
    assert isinstance(app_result, int) and not isinstance(app_result, bool)
    assert reservation_of(session_factory).status == "overbooked"
    assert [sold_of(fetch_scalar, room_type_id, d) for d in stay] == [2] * nights


@pytest.mark.parametrize("nights", [1, 2], ids=["1박", "2박"])
def test_마지막_1실에_OTA가_먼저_재고를_잡으면_자체_앱은_잠금_대기_후_매진(engine, session, session_factory, room_type_id, fake, notifier, fetch_scalar, nights):
    # 관점: 겹치는 날짜 동시 예약 (OTA 먼저), OTA 마지막 재고 갱신 직후 앱 출발, 앱 UPDATE가 끝나지 않는 것으로 잠금 대기 확인
    stay = [D1 + timedelta(days=i) for i in range(nights)]
    for d in stay:
        add_inventory(session, room_type_id, d, total=1, sold=0)
    fake.set("X1", ota(room_type_id, D1, D1 + timedelta(days=nights)))
    threads = {}
    app_go, app_entered, app_finished = threading.Event(), threading.Event(), threading.Event()
    observed = {}

    def on_before(ident, dates):
        if ident == threads.get("app"):
            app_entered.set()

    def on_after(ident, dates):
        if ident == threads.get("app"):
            app_finished.set()
        elif ident == threads.get("ota") and stay[-1] in dates and not app_go.is_set():
            # OTA가 재고 행을 잡은 채 미커밋인 동안 앱 출발, 0.5초 안에 끝나지 않으면 잠금 대기
            app_go.set()
            observed["app_entered"] = app_entered.wait(10)
            observed["app_blocked"] = not app_finished.wait(0.5)

    def ota_side():
        threads["ota"] = threading.get_ident()
        return apply(session_factory, fake, "E1", notifier=notifier)

    def app_side():
        assert app_go.wait(10)
        threads["app"] = threading.get_ident()
        with session_factory() as s:
            return create_reservation(s, ReservationRequest(room_type_id, D1, D1 + timedelta(days=nights)))

    with watch_statements(engine, INVENTORY_WRITE, on_before, on_after):
        ota_result, app_result = run_pair(ota_side, app_side)

    assert observed == {"app_entered": True, "app_blocked": True}
    assert not isinstance(ota_result, Exception)
    assert isinstance(app_result, SoldOutError)
    assert reservation_of(session_factory).status == "confirmed"
    assert [sold_of(fetch_scalar, room_type_id, d) for d in stay] == [1] * nights
