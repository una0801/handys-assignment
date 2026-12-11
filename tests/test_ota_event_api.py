"""OTA 이벤트 API: 응답 코드 (재고·상태 검증은 서비스 테스트)"""
from datetime import date, timedelta

import pytest

from tests.fakes import CHANNEL_EVENT_INSERT, INVENTORY_WRITE, FakeNotifier, FakeOtaClient, inject_db_error
from tests.helpers import add_inventory, add_reservation, sold_of

D1 = date(2026, 12, 24)
D2 = D1 + timedelta(days=1)
CHANNEL = "ota_a"


def ota(room_type_id, check_in=D1, check_out=D2, status="confirmed", external_id="X1"):
    from app.clients.ota import OtaReservation

    return OtaReservation(
        external_id=external_id, status=status,
        room_type_id=room_type_id, check_in=check_in, check_out=check_out,
    )


def outcome():
    from app.services.ota_events import ApplyOutcome

    return ApplyOutcome


def post_event(client, fake, event_id="E1", event_type="created", external_id="X1", channel=CHANNEL, notifier=None):
    # 가짜 OTA 클라이언트 주입, client 픽스처 종료 시 override 정리
    from app.clients.ota import get_ota_client
    from app.main import app

    app.dependency_overrides[get_ota_client] = lambda: fake
    if notifier is not None:
        # ADR 0003: notifier는 get_notifier 의존성, 지정 안 하면 기본 notifier
        from app.clients.notifier import get_notifier

        app.dependency_overrides[get_notifier] = lambda: notifier
    return client.post(
        f"/ota/{channel}/events",
        json={"event_id": event_id, "external_id": external_id, "event_type": event_type},
    )


def nothing_left(fetch_scalar):
    return (
        fetch_scalar("SELECT COUNT(*) FROM channel_events"),
        fetch_scalar("SELECT COUNT(*) FROM reservations"),
    ) == (0, 0)


@pytest.fixture
def fake():
    return FakeOtaClient()


def test_OTA_조회_timeout이면_503이고_pending_행_없이_재전송하면_반영(client, session, room_type_id, fake, fetch_scalar):
    # ADR 0002 "조회 timeout → 5xx, pending 행 없음", ADR 0004 "timeout 후 재전송 → 정상 반영"
    from app.clients.ota import OtaLookupError

    add_inventory(session, room_type_id, D1, total=2)
    fake.set("X1", OtaLookupError("timeout"), ota(room_type_id))

    first = post_event(client, fake)
    assert first.status_code == 503
    assert nothing_left(fetch_scalar)
    assert sold_of(fetch_scalar, room_type_id, D1) == 0

    resent = post_event(client, fake)
    assert resent.status_code == 200
    assert resent.json() == {"result": outcome().APPLIED.value}
    assert fetch_scalar("SELECT status FROM reservations WHERE external_id = 'X1'") == "confirmed"
    assert sold_of(fetch_scalar, room_type_id, D1) == 1
    assert fetch_scalar("SELECT COUNT(*) FROM channel_events") == 1


def test_재고_갱신_중_데드락이면_503이고_재전송하면_반영(engine, client, session, room_type_id, fake, fetch_scalar):
    # ADR 0002 "데드락 → 5xx, 재전송 후 반영"
    add_inventory(session, room_type_id, D1, total=2)
    fake.set("X1", ota(room_type_id))

    with inject_db_error(engine, 1213, INVENTORY_WRITE):
        first = post_event(client, fake)
        assert first.status_code == 503
        assert nothing_left(fetch_scalar)
        resent = post_event(client, fake)

    assert resent.status_code == 200
    assert sold_of(fetch_scalar, room_type_id, D1) == 1


def test_락_대기_시간을_넘기면_503(engine, client, session, room_type_id, fake, fetch_scalar):
    # ADR 0004 결과: innodb_lock_wait_timeout 초과 1205 → 5xx
    add_inventory(session, room_type_id, D1, total=2)
    fake.set("X1", ota(room_type_id))

    with inject_db_error(engine, 1205, CHANNEL_EVENT_INSERT):
        response = post_event(client, fake)

    assert response.status_code == 503
    assert nothing_left(fetch_scalar)
    assert sold_of(fetch_scalar, room_type_id, D1) == 0


@pytest.mark.parametrize("pms_exists, expected", [(False, "OTA_NOT_FOUND"), (True, "RECONCILE_MISMATCH")])
def test_OTA에_예약이_없는_두_분기는_200(client, session, room_type_id, fake, pms_exists, expected):
    # ADR 0002 실패 (OTA 예약 없음은 200), code.md 응답
    add_inventory(session, room_type_id, D1, total=1, sold=1 if pms_exists else 0)
    if pms_exists:
        add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2)
    fake.set("X1", None)

    response = post_event(client, fake)

    assert response.status_code == 200
    assert response.json() == {"result": outcome()[expected].value}


def test_OTA_객실_타입이_바뀌면_200이고_대사_작업_결과(client, session, room_type_id, fake, fetch_scalar):
    # 승인된 결정: 객실 타입 변경은 reconcile_mismatch, 이벤트 기록
    from tests.helpers import add_room_type

    new_room_type_id = add_room_type(session, "deluxe")
    add_inventory(session, room_type_id, D1, total=1, sold=1)
    add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2)
    fake.set("X1", ota(new_room_type_id))

    response = post_event(client, fake, event_type="modified")

    assert response.status_code == 200
    assert response.json() == {"result": outcome().RECONCILE_MISMATCH.value}
    assert fetch_scalar("SELECT COUNT(*) FROM channel_events") == 1


@pytest.mark.parametrize("ota_status", ["pending", "overbooked", "foo"])
def test_OTA_상태가_confirmed_cancelled가_아니면_503이고_남는_행_없음(client, session, room_type_id, fake, fetch_scalar, ota_status):
    # 승인된 결정: 알 수 없는 OTA 상태는 OtaLookupError와 같은 503
    add_inventory(session, room_type_id, D1, total=2)
    fake.set("X1", ota(room_type_id, status=ota_status))

    response = post_event(client, fake)

    assert response.status_code == 503
    assert nothing_left(fetch_scalar)
    assert sold_of(fetch_scalar, room_type_id, D1) == 0


@pytest.mark.parametrize("ota_status", ["confirmed", "cancelled"])
@pytest.mark.parametrize("check_in, check_out", [(D1, D1), (D2, D1)], ids=["same_day", "reversed"])
@pytest.mark.parametrize("pms_exists", [False, True], ids=["new_row", "existing_row"])
def test_OTA가_체크아웃이_체크인보다_늦지_않은_예약을_주면_503이고_변화_없음(client_no_raise, session, room_type_id, fake, fetch_scalar, check_in, check_out, pms_exists, ota_status):
    # 승인된 결정: 잘못된 OTA 날짜는 조회 실패와 같은 503, 재전송에 맡김
    add_inventory(session, room_type_id, D1, total=2, sold=1 if pms_exists else 0)
    if pms_exists:
        add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2)
    fake.set("X1", ota(room_type_id, check_in, check_out, status=ota_status))

    response = post_event(client_no_raise, fake)

    assert response.status_code == 503
    assert fetch_scalar("SELECT COUNT(*) FROM channel_events") == 0
    assert fetch_scalar("SELECT COUNT(*) FROM reservations") == (1 if pms_exists else 0)
    assert fetch_scalar("SELECT COUNT(*) FROM inventory") == 1
    assert sold_of(fetch_scalar, room_type_id, D1) == (1 if pms_exists else 0)
    if pms_exists:
        assert fetch_scalar(
            "SELECT COUNT(*) FROM reservations WHERE check_in = :ci AND check_out = :co AND status = 'confirmed'",
            {"ci": D1, "co": D2},
        ) == 1


@pytest.mark.parametrize(
    "overrides",
    [
        {"event_id": "E" * 65},
        {"external_id": "X" * 65},
        {"event_type": "m" * 33},
        {"channel": "c" * 33},
        {"channel": "app"},
        {"channel": "APP"},
        {"channel": "Àpp"},
        {"channel": "ａｐｐ"},
    ],
    ids=[
        "event_id_65", "external_id_65", "event_type_33", "channel_33",
        "channel_app", "channel_APP", "channel_accent_app", "channel_fullwidth_app",
    ],
)
def test_요청_값이_길이_제한을_넘거나_channel이_app이거나_허용_문자_밖이면_422(client, session, room_type_id, fake, fetch_scalar, overrides):
    # 경계값 관점: 컬럼 길이 초과, 자체 앱 channel 사칭 (대문자·악센트·전각 포함)
    fake.set(overrides.get("external_id", "X1"), ota(room_type_id))

    response = post_event(client, fake, **overrides)

    assert response.status_code == 422
    assert nothing_left(fetch_scalar)
    assert fake.calls == []


def test_요청_값이_길이_제한과_같으면_정상_처리(client, session, room_type_id, fake, fetch_scalar):
    # 경계값 관점: event_id·external_id 64자, event_type·channel 32자
    external_id = "X" * 64
    add_inventory(session, room_type_id, D1, total=2)
    fake.set(external_id, ota(room_type_id, external_id=external_id))

    response = post_event(
        client, fake, event_id="E" * 64, event_type="m" * 32, external_id=external_id, channel="c" * 32,
    )

    assert response.status_code == 200
    assert response.json() == {"result": outcome().APPLIED.value}
    assert fetch_scalar(
        "SELECT COUNT(*) FROM channel_events WHERE channel = :ch AND event_id = :ev "
        "AND external_id = :ext AND event_type = :type",
        {"ch": "c" * 32, "ev": "E" * 64, "ext": external_id, "type": "m" * 32},
    ) == 1
    assert sold_of(fetch_scalar, room_type_id, D1) == 1


def test_1062가_아닌_무결성_오류면_500(client_no_raise, session, room_type_id, fake, fetch_scalar):
    # ADR 0004 "1062 외 무결성 오류 → 5xx", 존재하지 않는 객실 타입으로 실제 FK 1452 발생
    fake.set("X1", ota(room_type_id + 999_999))

    response = post_event(client_no_raise, fake)

    assert response.status_code == 500
    assert nothing_left(fetch_scalar)


def test_같은_이벤트를_순차로_재전송하면_200이고_변화_없음(client, session, room_type_id, fake, fetch_scalar):
    # ADR 0004 "같은 이벤트 순차 재전송 → 200, 변화 없음"
    add_inventory(session, room_type_id, D1, total=2)
    fake.set("X1", ota(room_type_id))

    first = post_event(client, fake)
    resent = post_event(client, fake)

    assert (first.status_code, resent.status_code) == (200, 200)
    assert resent.json() == {"result": outcome().DUPLICATE.value}
    assert sold_of(fetch_scalar, room_type_id, D1) == 1
    assert fetch_scalar("SELECT COUNT(*) FROM channel_events") == 1
    assert len(fake.calls) == 1


def test_notifier가_실패해도_200이고_운영_작업_유지(client, session, room_type_id, fake, fetch_scalar):
    # ADR 0003 확인 방법 "notifier 실패 → 응답 200, ops_tasks 유지"
    add_inventory(session, room_type_id, D1, total=1, sold=1)
    fake.set("X1", ota(room_type_id))
    notifier = FakeNotifier(error=RuntimeError("slack down"))

    response = post_event(client, fake, notifier=notifier)

    assert response.status_code == 200
    assert len(notifier.calls) == 1
    assert fetch_scalar("SELECT status FROM reservations WHERE external_id = 'X1'") == "overbooked"
    assert fetch_scalar("SELECT COUNT(*) FROM ops_tasks WHERE type = 'overbooking' AND status = 'open'") == 1
    assert sold_of(fetch_scalar, room_type_id, D1) == 2
