"""대사 서비스: 불일치 판정, 비교 대상, 이벤트 생성, 실패 격리 (ADR 0005)"""
import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from tests.fakes import INVENTORY_WRITE, FakeNotifier, FakeOtaClient, inject_db_error
from tests.helpers import (
    CHANNEL,
    D1,
    D2,
    D3,
    D4,
    RETRYABLE,
    add_app_reservation,
    add_inventory,
    add_inventory_range,
    add_reservation,
    add_room_type,
    count,
    ota,
    reconcile,
    reservation_of,
    sold_of,
)

SINCE = D1


@pytest.fixture
def fake():
    return FakeOtaClient()


def summary(items):
    # 결과 비교용, fields 순서는 정하지 않았으므로 집합
    return [(i.external_id, i.kind, set(i.fields), i.result) for i in items]


def fetched_ids(fake):
    return [external_id for _, external_id in fake.calls]


def reconcile_events(session_factory):
    with session_factory() as s:
        return s.execute(
            text("SELECT event_id, external_id, event_type FROM channel_events ORDER BY external_id, id")
        ).mappings().all()


def open_reconcile_tasks(fetch_scalar):
    return fetch_scalar(
        "SELECT COUNT(*) FROM ops_tasks WHERE type = 'reconcile_mismatch' AND status = 'open'"
    )


# 불일치 판정

def test_양쪽이_같으면_불일치_없고_OTA_조회와_이벤트_없음(session, session_factory, room_type_id, fake, fetch_scalar):
    # ADR 0005 확인 방법 "양쪽이 같으면 OTA 조회, 이벤트 없음"
    add_reservation(session, room_type_id, check_in=D1, check_out=D2)
    fake.set_list([ota(room_type_id, D1, D2)])

    items = reconcile(session_factory, fake, SINCE)

    assert items == []
    assert fake.list_calls == [(CHANNEL, SINCE)]
    assert fake.calls == []
    assert count(fetch_scalar, "channel_events") == 0


def test_OTA에만_있는_예약은_ota_only로_반영되어_예약_행_생성과_재고_차감(session, session_factory, room_type_id, fake, fetch_scalar):
    # ADR 0005 확인 방법 "OTA에만 있음 → 예약 행 생성, 재고 차감"
    add_inventory(session, room_type_id, D1, total=2, sold=0)
    fake.set_list([ota(room_type_id, D1, D2)])
    fake.set("X1", ota(room_type_id, D1, D2))

    items = reconcile(session_factory, fake, SINCE)

    assert summary(items) == [("X1", "ota_only", set(), "applied")]
    assert reservation_of(session_factory).status == "confirmed"
    assert sold_of(fetch_scalar, room_type_id, D1) == 1


def test_PMS에만_있는_확정_예약은_pms_only로_재고_유지하고_ota_not_found_작업(session, session_factory, room_type_id, fake, fetch_scalar):
    # ADR 0005 확인 방법 "PMS에만 있는 확정 예약 → 재고 유지, ota_not_found 작업"
    add_inventory(session, room_type_id, D1, total=1, sold=1)
    add_reservation(session, room_type_id, check_in=D1, check_out=D2)
    fake.set_list([])
    fake.set("X1", None)

    items = reconcile(session_factory, fake, SINCE)

    assert summary(items) == [("X1", "pms_only", set(), "reconcile_mismatch")]
    assert sold_of(fetch_scalar, room_type_id, D1) == 1
    assert reservation_of(session_factory).status == "confirmed"
    assert open_reconcile_tasks(fetch_scalar) == 1
    assert fetch_scalar(
        "SELECT JSON_UNQUOTE(JSON_EXTRACT(detail, '$.reason')) FROM ops_tasks"
    ) == "ota_not_found"


@pytest.mark.parametrize(
    ("pms_status", "ota_status", "mismatch"),
    [
        ("confirmed", "cancelled", True),
        ("cancelled", "confirmed", True),
        ("overbooked", "confirmed", False),
        ("overbooked", "cancelled", True),
    ],
)
def test_상태가_다르면_changed이고_PMS_overbooked와_OTA_confirmed는_같은_것으로_봄(session, session_factory, room_type_id, fake, pms_status, ota_status, mismatch):
    # ADR 0005 확인 방법 "PMS overbooked와 OTA confirmed는 불일치 아님", 상태 전이 관점: 상태 조합
    add_inventory(session, room_type_id, D1, total=1, sold=1)
    add_reservation(session, room_type_id, check_in=D1, check_out=D2, status=pms_status)
    fake.set_list([ota(room_type_id, D1, D2, status=ota_status)])
    fake.set("X1", ota(room_type_id, D1, D2, status=ota_status))

    items = reconcile(session_factory, fake, SINCE)

    if mismatch:
        assert [(i.external_id, i.kind, set(i.fields)) for i in items] == [("X1", "changed", {"status"})]
        assert fetched_ids(fake) == ["X1"]
    else:
        assert items == []
        assert fake.calls == []


@pytest.mark.parametrize("field", ["room_type_id", "check_in", "check_out"])
def test_객실_체크인_체크아웃_중_하나만_달라도_changed(session, session_factory, room_type_id, fake, field):
    # ADR 0005 결정 "객실, 체크인, 체크아웃 중 하나라도 다름", 경계값 관점: 한 항목만 다름
    other_room_type_id = add_room_type(session, "deluxe")
    add_inventory_range(session, room_type_id, D1, nights=3, total=5)
    add_inventory_range(session, other_room_type_id, D1, nights=3, total=5)
    for stay_date in (D1, D2):
        session.execute(
            text("UPDATE inventory SET sold = 1 WHERE room_type_id = :rt AND stay_date = :d"),
            {"rt": room_type_id, "d": stay_date},
        )
    session.commit()
    add_reservation(session, room_type_id, check_in=D1, check_out=D3)
    listed = {
        "room_type_id": ota(other_room_type_id, D1, D3),
        "check_in": ota(room_type_id, D2, D3),
        "check_out": ota(room_type_id, D1, D4),
    }[field]
    fake.set_list([listed])
    fake.set("X1", listed)

    items = reconcile(session_factory, fake, SINCE)

    assert [(i.external_id, i.kind, set(i.fields)) for i in items] == [("X1", "changed", {field})]
    assert fetched_ids(fake) == ["X1"]


def test_상태와_날짜가_함께_달라도_이벤트_1건(session, session_factory, room_type_id, fake, fetch_scalar):
    # ADR 0005 확인 방법 "상태와 날짜가 함께 달라도 이벤트 1건"
    add_inventory(session, room_type_id, D1, total=1, sold=1)
    add_inventory(session, room_type_id, D2, total=1, sold=0)
    add_reservation(session, room_type_id, check_in=D1, check_out=D2)
    listed = ota(room_type_id, D2, D3, status="cancelled")
    fake.set_list([listed])
    fake.set("X1", listed)

    items = reconcile(session_factory, fake, SINCE)

    assert [(i.external_id, i.kind, set(i.fields)) for i in items] == [
        ("X1", "changed", {"status", "check_in", "check_out"})
    ]
    assert fetched_ids(fake) == ["X1"]
    assert count(fetch_scalar, "channel_events") == 1


def test_한쪽에만_있는_취소_예약은_불일치_아님(session, session_factory, room_type_id, fake, fetch_scalar):
    # ADR 0005 확인 방법 "한쪽에만 있는 취소 예약은 불일치 아님"
    add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2, status="cancelled")
    fake.set_list([ota(room_type_id, D1, D2, status="cancelled", external_id="X2")])

    items = reconcile(session_factory, fake, SINCE)

    assert items == []
    assert fake.calls == []
    assert count(fetch_scalar, "channel_events") == 0


def test_운영자_확인_대기_불일치를_두_번_대사하면_이벤트_2행_작업_1건(session, session_factory, room_type_id, fake, fetch_scalar):
    # ADR 0005 확인 방법 "운영자 확인 대기 불일치 2회 대사 → 이벤트 2행, 작업 1건"
    other_room_type_id = add_room_type(session, "deluxe")
    add_inventory(session, room_type_id, D1, total=1, sold=1)
    add_inventory(session, other_room_type_id, D1, total=1, sold=0)
    add_reservation(session, room_type_id, check_in=D1, check_out=D2)
    fake.set_list([ota(other_room_type_id, D1, D2)])
    fake.set("X1", ota(other_room_type_id, D1, D2))

    first = reconcile(session_factory, fake, SINCE)
    second = reconcile(session_factory, fake, SINCE)

    expected = [("X1", "changed", {"room_type_id"}, "reconcile_mismatch")]
    assert summary(first) == expected
    assert summary(second) == expected
    assert len(reconcile_events(session_factory)) == 2
    assert open_reconcile_tasks(fetch_scalar) == 1
    assert sold_of(fetch_scalar, room_type_id, D1) == 1
    assert sold_of(fetch_scalar, other_room_type_id, D1) == 0


def test_OTA가_체크아웃을_since_이하로_옮기면_pms_only로_잡고_재조회_날짜로_반영(session, session_factory, room_type_id, fake, fetch_scalar):
    # ADR 0005 확인 방법 "OTA가 체크아웃을 since 이하로 옮김 → pms_only, 재조회 날짜로 반영"
    add_inventory(session, room_type_id, D1, total=1, sold=0)
    add_inventory_range(session, room_type_id, D2, nights=2, total=1, sold=1)
    add_reservation(session, room_type_id, check_in=D2, check_out=D4)
    fake.set_list([ota(room_type_id, D1, D2)])
    fake.set("X1", ota(room_type_id, D1, D2))

    items = reconcile(session_factory, fake, D2)

    assert summary(items) == [("X1", "pms_only", set(), "applied")]
    reservation = reservation_of(session_factory)
    assert (reservation.check_in, reservation.check_out) == (D1, D2)
    assert sold_of(fetch_scalar, room_type_id, D1) == 1
    assert sold_of(fetch_scalar, room_type_id, D2) == 0
    assert sold_of(fetch_scalar, room_type_id, D3) == 0


# 비교 대상

def test_PMS_예약의_체크아웃이_since와_같으면_제외하고_다음_날이면_포함(session, session_factory, room_type_id, fake):
    # ADR 0005 확인 방법 "check_out == since는 양쪽 모두 제외", 경계값 관점: PMS 쪽
    add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2)
    add_reservation(session, room_type_id, external_id="X2", check_in=D2, check_out=D3)
    fake.set_list([])
    fake.set("X2", None)

    items = reconcile(session_factory, fake, D2)

    assert [(i.external_id, i.kind) for i in items] == [("X2", "pms_only")]
    assert fetched_ids(fake) == ["X2"]


def test_OTA_목록의_체크아웃이_since와_같으면_제외(session, session_factory, room_type_id, fake, fetch_scalar):
    # ADR 0005 확인 방법 "check_out == since는 양쪽 모두 제외", 경계값 관점: OTA 쪽
    fake.set_list([ota(room_type_id, D1, D2, external_id="X3")])
    fake.set("X3", ota(room_type_id, D1, D2, external_id="X3"))

    items = reconcile(session_factory, fake, D2)

    assert items == []
    assert fake.calls == []
    assert count(fetch_scalar, "reservations") == 0


def test_다른_채널_app_채널_pending_행은_비교하지_않음(session, session_factory, room_type_id, fake, fetch_scalar):
    # ADR 0005 확인 방법 "다른 채널, app, pending 행 제외"
    add_app_reservation(session, room_type_id, D1, D2)
    add_reservation(session, room_type_id, channel="ota_b", external_id="X9", check_in=D1, check_out=D2)
    add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2, status="pending")
    fake.set_list([])

    items = reconcile(session_factory, fake, SINCE)

    assert items == []
    assert fake.calls == []
    assert count(fetch_scalar, "channel_events") == 0


def test_OTA_목록에_같은_예약이_중복되면_1건만_처리(session, session_factory, room_type_id, fake, fetch_scalar):
    # ADR 0005 확인 방법 "OTA 목록의 같은 예약 중복은 1건", 중복 관점
    add_inventory(session, room_type_id, D1, total=2, sold=0)
    fake.set_list([ota(room_type_id, D1, D2), ota(room_type_id, D1, D2)])
    fake.set("X1", ota(room_type_id, D1, D2))

    items = reconcile(session_factory, fake, SINCE)

    assert summary(items) == [("X1", "ota_only", set(), "applied")]
    assert fetched_ids(fake) == ["X1"]
    assert count(fetch_scalar, "channel_events") == 1
    assert sold_of(fetch_scalar, room_type_id, D1) == 1


# 이벤트와 재실행

def test_불일치마다_rc_접두사의_서로_다른_reconcile_이벤트_1행(session, session_factory, room_type_id, fake):
    # ADR 0005 확인 방법 "불일치마다 reconcile 이벤트 1행", 결정 "event_id는 건마다 새 uuid에 rc: 접두사"
    add_inventory(session, room_type_id, D1, total=1)
    add_inventory(session, room_type_id, D3, total=1)
    first, second = ota(room_type_id, D1, D2, external_id="X1"), ota(room_type_id, D3, D4, external_id="X2")
    fake.set_list([first, second])
    fake.set("X1", first)
    fake.set("X2", second)

    reconcile(session_factory, fake, SINCE)

    events = reconcile_events(session_factory)
    assert [(e.external_id, e.event_type) for e in events] == [("X1", "reconcile"), ("X2", "reconcile")]
    assert all(e.event_id.startswith("rc:") and len(e.event_id) <= 64 for e in events)
    assert len({e.event_id for e in events}) == 2


def test_같은_불일치를_두_번_대사해도_duplicate가_아니고_작업은_1건(session, session_factory, room_type_id, fake, fetch_scalar):
    # ADR 0005 확인 방법 "같은 불일치 두 번 실행 → duplicate 아님, 작업 1건", 중복·재전송 관점
    add_inventory(session, room_type_id, D1, total=1, sold=1)
    add_reservation(session, room_type_id, check_in=D1, check_out=D2)
    fake.set_list([])
    fake.set("X1", None)

    first = reconcile(session_factory, fake, SINCE)
    second = reconcile(session_factory, fake, SINCE)

    assert [i.result for i in first] == ["reconcile_mismatch"]
    assert [i.result for i in second] == ["reconcile_mismatch"]
    events = reconcile_events(session_factory)
    assert len(events) == 2
    assert len({e.event_id for e in events}) == 2
    assert open_reconcile_tasks(fetch_scalar) == 1
    assert sold_of(fetch_scalar, room_type_id, D1) == 1


def test_목록_이후_OTA_상태가_바뀌면_재조회_값으로_반영(session, session_factory, room_type_id, fake, fetch_scalar):
    # ADR 0005 확인 방법 "목록 이후 OTA 상태 변경 → 재조회 값으로 반영"
    add_inventory(session, room_type_id, D1, total=1, sold=0)
    fake.set_list([ota(room_type_id, D1, D2)])
    fake.set("X1", ota(room_type_id, D1, D2, status="cancelled"))

    items = reconcile(session_factory, fake, SINCE)

    assert summary(items) == [("X1", "ota_only", set(), "applied")]
    assert reservation_of(session_factory).status == "cancelled"
    assert sold_of(fetch_scalar, room_type_id, D1) == 0


def test_반영된_불일치는_다음_대사에서_다시_잡히지_않음(session, session_factory, room_type_id, fake, fetch_scalar):
    # ADR 0005 확인 방법 "반영된 불일치는 다음 실행에서 다시 잡히지 않음"
    add_inventory(session, room_type_id, D1, total=2, sold=0)
    fake.set_list([ota(room_type_id, D1, D2)])
    fake.set("X1", ota(room_type_id, D1, D2))

    reconcile(session_factory, fake, SINCE)
    second = reconcile(session_factory, fake, SINCE)

    assert second == []
    assert fetched_ids(fake) == ["X1"]
    assert sold_of(fetch_scalar, room_type_id, D1) == 1


# 실패 격리

def two_ota_only(session, room_type_id, fake):
    # X1은 D1, X2는 D3 숙박, 둘 다 PMS에 없음
    add_inventory(session, room_type_id, D1, total=1)
    add_inventory(session, room_type_id, D3, total=1)
    first, second = ota(room_type_id, D1, D2, external_id="X1"), ota(room_type_id, D3, D4, external_id="X2")
    fake.set_list([first, second])
    fake.set("X2", second)
    return first


def x1_left(fetch_scalar):
    return (
        fetch_scalar("SELECT COUNT(*) FROM reservations WHERE external_id = 'X1'"),
        fetch_scalar("SELECT COUNT(*) FROM channel_events WHERE external_id = 'X1'"),
    )


def test_한_건_OTA_조회_실패는_그_건만_failed이고_나머지는_반영(session, session_factory, room_type_id, fake, fetch_scalar):
    # ADR 0005 확인 방법 "한 건 조회 실패 → 그 건만 failed, 나머지 반영"
    from app.clients.ota import OtaLookupError

    two_ota_only(session, room_type_id, fake)
    fake.set("X1", OtaLookupError("timeout"))

    items = reconcile(session_factory, fake, SINCE)

    assert summary(items) == [("X1", "ota_only", set(), "failed"), ("X2", "ota_only", set(), "applied")]
    assert x1_left(fetch_scalar) == (0, 0)
    assert sold_of(fetch_scalar, room_type_id, D1) == 0
    assert sold_of(fetch_scalar, room_type_id, D3) == 1


def test_재조회_날짜가_잘못된_건은_그_건만_failed이고_대사는_계속되어_나머지는_반영(session, session_factory, room_type_id, fake, fetch_scalar):
    # 승인된 결정: 잘못된 OTA 날짜는 조회 실패와 같은 처리, X1이 앞 순서라 중단되면 X2 미반영
    two_ota_only(session, room_type_id, fake)
    fake.set("X1", ota(room_type_id, D2, D1, external_id="X1"))

    items = reconcile(session_factory, fake, SINCE)

    assert summary(items) == [("X1", "ota_only", set(), "failed"), ("X2", "ota_only", set(), "applied")]
    assert x1_left(fetch_scalar) == (0, 0)
    assert sold_of(fetch_scalar, room_type_id, D1) == 0
    assert sold_of(fetch_scalar, room_type_id, D3) == 1


@pytest.mark.parametrize("code", RETRYABLE)
def test_한_건_데드락은_그_건만_롤백되어_failed이고_나머지는_반영(engine, session, session_factory, room_type_id, fake, fetch_scalar, code):
    # ADR 0005 확인 방법 "한 건 데드락 → 그 건만 failed, 나머지 반영", 락 대기 초과(1205) 포함
    first = two_ota_only(session, room_type_id, fake)
    fake.set("X1", first)

    with inject_db_error(engine, code, INVENTORY_WRITE, on_date=D1, times=1):
        items = reconcile(session_factory, fake, SINCE)

    assert summary(items) == [("X1", "ota_only", set(), "failed"), ("X2", "ota_only", set(), "applied")]
    assert x1_left(fetch_scalar) == (0, 0)
    assert sold_of(fetch_scalar, room_type_id, D1) == 0
    assert sold_of(fetch_scalar, room_type_id, D3) == 1


def test_실패한_건은_다음_대사에서_반영(session, session_factory, room_type_id, fake, fetch_scalar):
    # ADR 0005 확인 방법 "실패 건은 다음 실행에서 반영", 실패 후 재전송 관점
    from app.clients.ota import OtaLookupError

    first = two_ota_only(session, room_type_id, fake)
    fake.set("X1", OtaLookupError("timeout"))
    reconcile(session_factory, fake, SINCE)
    fake.set("X1", first)

    items = reconcile(session_factory, fake, SINCE)

    assert summary(items) == [("X1", "ota_only", set(), "applied")]
    assert reservation_of(session_factory).status == "confirmed"
    assert sold_of(fetch_scalar, room_type_id, D1) == 1


def test_OTA_목록_조회_실패면_대사_전체가_실패하고_변화_없음(session, session_factory, room_type_id, fake, fetch_scalar):
    # ADR 0005 확인 방법 "목록 조회 실패 → 변화 없음", 외부 실패 관점
    from app.clients.ota import OtaLookupError

    add_inventory(session, room_type_id, D1, total=1, sold=1)
    add_reservation(session, room_type_id, check_in=D1, check_out=D2)
    fake.set_list(OtaLookupError("timeout"))

    with pytest.raises(OtaLookupError):
        reconcile(session_factory, fake, SINCE)

    assert fake.calls == []
    assert count(fetch_scalar, "channel_events") == 0
    assert count(fetch_scalar, "ops_tasks") == 0
    assert reservation_of(session_factory).status == "confirmed"


def test_OTA_목록_상태가_confirmed_cancelled_외면_changed로_잡고_failed(session, session_factory, room_type_id, fake, fetch_scalar):
    # ADR 0005 결정 "confirmed, cancelled 외의 값이면 changed로 잡고 반영 단계에서 failed"
    add_inventory(session, room_type_id, D1, total=1, sold=1)
    add_reservation(session, room_type_id, check_in=D1, check_out=D2)
    fake.set_list([ota(room_type_id, D1, D2, status="unknown")])
    fake.set("X1", ota(room_type_id, D1, D2, status="unknown"))

    items = reconcile(session_factory, fake, SINCE)

    assert summary(items) == [("X1", "changed", {"status"}, "failed")]
    assert reservation_of(session_factory).status == "confirmed"
    assert sold_of(fetch_scalar, room_type_id, D1) == 1
    assert count(fetch_scalar, "channel_events") == 0
    assert count(fetch_scalar, "ops_tasks") == 0


def test_그_밖의_DB_오류는_예외_전파하고_앞서_커밋된_건은_유지(engine, session, session_factory, room_type_id, fake, fetch_scalar):
    # ADR 0005 확인 방법 "그 밖의 DB 오류 → 예외 전파, 앞서 커밋된 건 유지", 롤백 관점
    first = two_ota_only(session, room_type_id, fake)
    fake.set("X1", first)

    with inject_db_error(engine, 3819, INVENTORY_WRITE, on_date=D3, times=1):
        with pytest.raises(OperationalError):
            reconcile(session_factory, fake, SINCE)

    assert reservation_of(session_factory).status == "confirmed"
    assert sold_of(fetch_scalar, room_type_id, D1) == 1
    assert sold_of(fetch_scalar, room_type_id, D3) == 0
    assert reservation_of(session_factory, "X2") is None
    assert fetch_scalar("SELECT COUNT(*) FROM channel_events WHERE external_id = 'X2'") == 0


def test_OTA에만_있고_상태가_알_수_없는_값이면_ota_only로_잡고_failed(session, session_factory, room_type_id, fake, fetch_scalar):
    # ADR 0005 확인 방법 "OTA에만 있고 상태가 알 수 없는 값 → ota_only, failed"
    add_inventory(session, room_type_id, D1, total=1, sold=0)
    fake.set_list([ota(room_type_id, D1, D2, status="unknown")])
    fake.set("X1", ota(room_type_id, D1, D2, status="unknown"))

    items = reconcile(session_factory, fake, SINCE)

    assert summary(items) == [("X1", "ota_only", set(), "failed")]
    assert count(fetch_scalar, "reservations") == 0
    assert count(fetch_scalar, "channel_events") == 0
    assert sold_of(fetch_scalar, room_type_id, D1) == 0


# 오버부킹 연동

def test_재고_0_날짜의_OTA_전용_예약은_overbooked이고_알림_1회_재대사해도_추가_없음(session, session_factory, room_type_id, fake, fetch_scalar):
    # ADR 0005 확인 방법 "재고 0 날짜의 OTA 전용 예약 → overbooked, 알림 1회", 부수효과 관점: 알림 횟수
    notifier = FakeNotifier()
    add_inventory(session, room_type_id, D1, total=1, sold=1)
    add_reservation(session, room_type_id, external_id="X0", check_in=D1, check_out=D2)
    fake.set_list([ota(room_type_id, D1, D2, external_id="X0"), ota(room_type_id, D1, D2)])
    fake.set("X1", ota(room_type_id, D1, D2))

    first = reconcile(session_factory, fake, SINCE, notifier=notifier)
    second = reconcile(session_factory, fake, SINCE, notifier=notifier)

    assert summary(first) == [("X1", "ota_only", set(), "applied")]
    assert reservation_of(session_factory).status == "overbooked"
    assert sold_of(fetch_scalar, room_type_id, D1) == 2
    assert len(notifier.calls) == 1
    assert second == []
