"""자체 앱 예약·취소 서비스: ADR 0001 조건부 UPDATE, ADR 0003 취소 규칙"""
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import date, timedelta

import pytest
from sqlalchemy import text

from app.services.booking import (
    ReservationRequest,
    SoldOutError,
    cancel_reservation,
    create_reservation,
)
from tests.helpers import (
    add_app_reservation,
    add_inventory,
    add_inventory_range,
    add_reservation,
    add_room_type,
    sold_of,
    status_of,
)

D1 = date(2026, 12, 24)
D2, D3, D4, D5 = (D1 + timedelta(days=i) for i in range(1, 5))


def book(session_factory, room_type_id, check_in, check_out):
    # 서비스가 트랜잭션을 소유하므로 호출마다 새 세션
    with session_factory() as s:
        return create_reservation(s, ReservationRequest(room_type_id, check_in, check_out))


def cancel(session_factory, reservation_id):
    with session_factory() as s:
        return cancel_reservation(s, reservation_id)


def unexpected(results, *allowed):
    # bool은 int 하위 타입이라 id 판정에서 제외
    return [r for r in results if not isinstance(r, allowed) or isinstance(r, bool)]


def confirmed_covering(fetch_scalar, room_type_id, stay_date):
    return fetch_scalar(
        "SELECT COUNT(*) FROM reservations WHERE room_type_id = :rt AND status = 'confirmed' "
        "AND check_in <= :d AND check_out > :d",
        {"rt": room_type_id, "d": stay_date},
    )


def test_재고_1실에_동시_요청_50건이면_정확히_1건만_성공(session, session_factory, room_type_id, run_concurrently, fetch_scalar):
    # ADR 0001: 재고 1실에 동시 요청 50건 → 정확히 1건 성공, sold = total
    add_inventory(session, room_type_id, D1, total=1)

    results = run_concurrently(50, lambda i: book(session_factory, room_type_id, D1, D2))

    assert unexpected(results, int, SoldOutError) == []
    assert sum(isinstance(r, int) for r in results) == 1
    assert sold_of(fetch_scalar, room_type_id, D1) == 1
    assert fetch_scalar("SELECT COUNT(*) FROM reservations") == 1


def test_겹치는_여러_박_예약_동시_요청은_데드락_없이_처리(session, session_factory, room_type_id, run_concurrently, fetch_scalar):
    # ADR 0001: 겹치는 여러 박 예약 동시 요청 → 데드락 없이 처리, 모든 날짜 sold <= total
    add_inventory_range(session, room_type_id, D1, nights=4, total=2)
    ranges = [(D1, D3), (D2, D4), (D1, D4), (D3, D5)]

    results = run_concurrently(20, lambda i: book(session_factory, room_type_id, *ranges[i % 4]))

    assert unexpected(results, int, SoldOutError) == []
    for d in (D1, D2, D3, D4):
        sold = sold_of(fetch_scalar, room_type_id, d)
        assert sold <= 2
        assert sold == confirmed_covering(fetch_scalar, room_type_id, d)


def test_3박_중_가운데_1박만_매진이면_전체_실패하고_다른_날짜_sold_불변(session, session_factory, room_type_id, fetch_scalar):
    # ADR 0001: 3박 중 1박만 매진 → 전체 실패, 앞 날짜 차감분도 롤백
    add_inventory(session, room_type_id, D1, total=2, sold=0)
    add_inventory(session, room_type_id, D2, total=1, sold=1)
    add_inventory(session, room_type_id, D3, total=2, sold=0)

    with pytest.raises(SoldOutError):
        book(session_factory, room_type_id, D1, D4)

    assert sold_of(fetch_scalar, room_type_id, D1) == 0
    assert sold_of(fetch_scalar, room_type_id, D2) == 1
    assert sold_of(fetch_scalar, room_type_id, D3) == 0
    assert fetch_scalar("SELECT COUNT(*) FROM reservations") == 0


def test_재고_2실에_순차_3건이면_2건_성공하고_3번째는_매진(session, session_factory, room_type_id, fetch_scalar):
    # 경계값 재고 2, ADR 0003: 재고 0에서 자체 앱 예약 → 실패, sold 변화 없음
    add_inventory(session, room_type_id, D1, total=2)

    book(session_factory, room_type_id, D1, D2)
    book(session_factory, room_type_id, D1, D2)
    with pytest.raises(SoldOutError):
        book(session_factory, room_type_id, D1, D2)

    assert sold_of(fetch_scalar, room_type_id, D1) == 2


def test_자체_앱_예약_취소_시_모든_숙박일_sold가_1_감소하고_행은_유지(session, session_factory, room_type_id, fetch_scalar):
    # ADR 0001: 자체 앱 예약 취소 → 모든 숙박일 sold - 1, ADR 0003: 행 삭제 안 함
    add_inventory_range(session, room_type_id, D1, nights=3, total=2, sold=1)
    reservation_id = add_app_reservation(session, room_type_id, D1, D4)

    cancel(session_factory, reservation_id)

    for d in (D1, D2, D3):
        assert sold_of(fetch_scalar, room_type_id, d) == 0
    assert status_of(fetch_scalar, reservation_id) == "cancelled"
    assert fetch_scalar("SELECT COUNT(*) FROM reservations") == 1


def test_같은_예약을_동시에_취소해도_sold는_1회만_감소(session, session_factory, room_type_id, run_concurrently, fetch_scalar):
    # 동시성 관점: sold=2에서 시작해 CHECK (sold >= 0)가 이중 감소를 가리지 않게
    add_inventory(session, room_type_id, D1, total=2, sold=2)
    target = add_app_reservation(session, room_type_id, D1, D2)
    add_app_reservation(session, room_type_id, D1, D2)

    results = run_concurrently(5, lambda i: cancel(session_factory, target))

    assert results == [None] * 5
    assert sold_of(fetch_scalar, room_type_id, D1) == 1
    assert status_of(fetch_scalar, target) == "cancelled"


def test_취소된_예약을_다시_취소해도_sold_변화_없음(session, session_factory, room_type_id, fetch_scalar):
    # 상태 전이 관점: 취소 두 번은 예외 없이 no-op
    add_inventory(session, room_type_id, D1, total=2, sold=2)
    target = add_app_reservation(session, room_type_id, D1, D2)
    add_app_reservation(session, room_type_id, D1, D2)

    cancel(session_factory, target)
    cancel(session_factory, target)

    assert sold_of(fetch_scalar, room_type_id, D1) == 1


def test_여러_박_예약은_숙박일만_차감하고_체크아웃_날과_다른_객실_타입은_불변(session, session_factory, room_type_id, fetch_scalar):
    # 경계값 여러 박·체크아웃 날, 부수효과 관점
    other_room_type_id = add_room_type(session, "deluxe")
    add_inventory_range(session, room_type_id, D1, nights=4, total=2)
    add_inventory(session, other_room_type_id, D1, total=2)

    reservation_id = book(session_factory, room_type_id, D1, D4)

    for d in (D1, D2, D3):
        assert sold_of(fetch_scalar, room_type_id, d) == 1
    assert sold_of(fetch_scalar, room_type_id, D4) == 0
    assert sold_of(fetch_scalar, other_room_type_id, D1) == 0
    assert fetch_scalar(
        "SELECT COUNT(*) FROM reservations WHERE id = :id "
        "AND channel = 'app' AND external_id IS NULL AND status = 'confirmed'",
        {"id": reservation_id},
    ) == 1


def test_오버부킹_상태에서_자체_앱_예약은_매진으로_실패(session, session_factory, room_type_id, fetch_scalar):
    # ADR 0003: 자체 앱은 sold < total로 계속 차단 (sold > total 상태 포함)
    add_inventory(session, room_type_id, D1, total=1, sold=2)

    with pytest.raises(SoldOutError):
        book(session_factory, room_type_id, D1, D2)

    assert sold_of(fetch_scalar, room_type_id, D1) == 2


@pytest.mark.parametrize(
    "inventory_dates, check_out",
    [((), D2), ((D1, D3), D4)],
    ids=["one_night_without_row", "middle_night_without_row"],
)
def test_재고_행이_없는_날짜가_있으면_매진과_같이_실패(session, session_factory, room_type_id, fetch_scalar, inventory_dates, check_out):
    # 승인된 결정: 재고 행 없는 날짜는 매진과 같은 처리, 다른 날짜 sold 불변
    for d in inventory_dates:
        add_inventory(session, room_type_id, d, total=2)

    with pytest.raises(SoldOutError):
        book(session_factory, room_type_id, D1, check_out)

    for d in inventory_dates:
        assert sold_of(fetch_scalar, room_type_id, d) == 0
    assert fetch_scalar("SELECT COUNT(*) FROM reservations") == 0


def test_OTA_흐름과_자체_앱_예약이_겹쳐도_데드락_없이_처리(engine, session, session_factory, room_type_id, fetch_scalar):
    # 락 순서 예약 행 → 재고 행 확인, ADR 0002 구현 시 OTA 부분은 OTA 서비스 호출로 교체 예정
    add_inventory(session, room_type_id, D1, total=5, sold=1)
    add_app_reservation(session, room_type_id, D1, D2)
    add_reservation(session, room_type_id, channel="ota_a", external_id="X1", check_in=D1, check_out=D2)

    with ThreadPoolExecutor(max_workers=1) as pool, engine.connect() as ota:
        ota.execute(text(
            "INSERT INTO reservations (channel, external_id, status) "
            "VALUES ('ota_a', 'X1', 'pending') ON DUPLICATE KEY UPDATE id = id"
        ))
        ota.execute(text(
            "SELECT id FROM reservations WHERE channel = 'ota_a' AND external_id = 'X1' FOR UPDATE"
        ))
        app_booking = pool.submit(book, session_factory, room_type_id, D1, D2)
        ota_error = None
        try:
            # 자체 앱이 락을 잡거나 대기에 들어갈 시간 확보 (PROCESS 권한 없어 락 대기 조회 불가)
            wait([app_booking], timeout=1)
            ota.execute(
                text("UPDATE inventory SET sold = sold + 1 WHERE room_type_id = :rt AND stay_date = :d"),
                {"rt": room_type_id, "d": D1},
            )
            ota.commit()
        except Exception as exc:
            ota_error = exc
            ota.rollback()
        app_result = app_booking.exception(timeout=60) or app_booking.result()

    assert ota_error is None
    assert isinstance(app_result, int)
    assert sold_of(fetch_scalar, room_type_id, D1) == 3
