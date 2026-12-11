"""자체 앱 예약·취소 API: 응답 코드와 요청 검증 (재고·상태 검증은 서비스 테스트)"""
from datetime import date, timedelta

import pytest

from tests.fakes import inject_db_error
from tests.helpers import (
    add_app_reservation,
    add_inventory,
    add_reservation,
    sold_of,
    status_of,
)

D1 = date(2026, 12, 24)
D2 = D1 + timedelta(days=1)


def reservation_body(room_type_id, check_in=D1, check_out=D2):
    return {"room_type_id": room_type_id, "check_in": check_in.isoformat(), "check_out": check_out.isoformat()}


def test_OTA_예약은_자체_앱_취소_API로_취소되지_않음(client, session, room_type_id, fetch_scalar):
    # ADR 0003: PMS 단독 취소는 OTA 예약과 결제가 남으므로 하지 않음
    add_inventory(session, room_type_id, D1, total=1, sold=1)
    reservation_id = add_reservation(session, room_type_id, channel="ota_a", external_id="X1", check_in=D1, check_out=D2)

    response = client.post(f"/reservations/{reservation_id}/cancel")

    assert response.status_code == 409
    assert status_of(fetch_scalar, reservation_id) == "confirmed"
    assert sold_of(fetch_scalar, room_type_id, D1) == 1


def test_예약_생성_성공_시_201과_confirmed_반환(client, session, room_type_id):
    # 응답 코드
    add_inventory(session, room_type_id, D1, total=1)

    response = client.post("/reservations", json=reservation_body(room_type_id))

    assert response.status_code == 201
    assert isinstance(response.json()["id"], int)
    assert response.json()["status"] == "confirmed"


def test_매진이면_예약_생성_409(client, session, room_type_id):
    # 응답 코드 (재고 행 없는 날짜는 서비스 테스트에서 SoldOutError로 확인)
    add_inventory(session, room_type_id, D1, total=1, sold=1)

    response = client.post("/reservations", json=reservation_body(room_type_id))

    assert response.status_code == 409


@pytest.mark.parametrize("check_in, check_out", [(D1, D1), (D2, D1)], ids=["same_day", "reversed"])
def test_체크아웃이_체크인보다_늦지_않으면_422(client, session, room_type_id, fetch_scalar, check_in, check_out):
    # 요청 검증, 경계값 같은 날과 역순
    add_inventory(session, room_type_id, D1, total=1)

    response = client.post("/reservations", json=reservation_body(room_type_id, check_in, check_out))

    assert response.status_code == 422
    assert sold_of(fetch_scalar, room_type_id, D1) == 0


def test_없는_객실_타입으로_예약하면_404이고_예약_행_없음(client_no_raise, room_type_id, fetch_scalar):
    # 승인된 결정: 재고 조회 API와 같은 404와 문구
    response = client_no_raise.post("/reservations", json=reservation_body(room_type_id + 999_999))

    assert response.status_code == 404
    assert response.json()["detail"] == "room type not found"
    assert fetch_scalar("SELECT COUNT(*) FROM reservations") == 0


def test_예약_취소_성공_시_200(client, session, room_type_id):
    # 응답 코드
    add_inventory(session, room_type_id, D1, total=1, sold=1)
    reservation_id = add_app_reservation(session, room_type_id, D1, D2)

    response = client.post(f"/reservations/{reservation_id}/cancel")

    assert response.status_code == 200


def test_없는_예약_취소는_404(client):
    # 응답 코드
    response = client.post("/reservations/999999/cancel")

    assert response.status_code == 404


def test_취소된_예약_재취소는_200(client, session, room_type_id):
    # code.md: 의도한 처리는 200
    add_inventory(session, room_type_id, D1, total=1, sold=0)
    reservation_id = add_app_reservation(session, room_type_id, D1, D2, status="cancelled")

    response = client.post(f"/reservations/{reservation_id}/cancel")

    assert response.status_code == 200


@pytest.mark.parametrize("code", [1205, 1213], ids=["lock_wait_timeout", "deadlock"])
def test_락_대기_초과나_데드락이면_503(client, engine, session, room_type_id, code):
    # ADR 0004: 1205·1213은 5xx로 재전송 유도
    add_inventory(session, room_type_id, D1, total=1)

    with inject_db_error(engine, code, times=None):
        response = client.post("/reservations", json=reservation_body(room_type_id))

    assert response.status_code == 503


def test_1205와_1213_외_DB_오류는_503이_아니라_500(client_no_raise, engine, session, room_type_id):
    # code.md: 503은 재전송 유도 대상만, 그 외 오류는 500
    add_inventory(session, room_type_id, D1, total=1)

    with inject_db_error(engine, 3819, times=None):
        response = client_no_raise.post("/reservations", json=reservation_body(room_type_id))

    assert response.status_code == 500
