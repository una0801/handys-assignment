"""데모 OTA 시나리오: 모의 OTA 저장·조회, 요청 시점 교체, 시나리오 4개 (승인된 데모 OTA 설계)"""
import pytest

from tests.fakes import FakeNotifier, FakeOtaClient
from tests.helpers import CHANNEL, D1, D2, add_inventory, add_ops_task, add_reservation, count, ota, sold_of


@pytest.fixture(autouse=True)
def demo_enabled(monkeypatch):
    # 요청 시점에 DEMO_ENABLED를 읽으므로 테스트마다 setenv
    monkeypatch.setenv("DEMO_ENABLED", "1")


@pytest.fixture(autouse=True)
def clear_demo_ota():
    # 모의 OTA는 모듈 싱글턴이라 테스트 간 상태가 남음, 구현 전에는 모듈이 없어 건너뜀
    try:
        from app.clients.demo_ota import demo_ota_client
    except ImportError:
        yield
        return
    demo_ota_client.clear()
    yield
    demo_ota_client.clear()


def reset(client, total_rooms=1):
    response = client.post("/demo/reset", json={"total_rooms": total_rooms, "stay_date": D1.isoformat()})
    assert response.status_code == 200
    return response.json()["room_type_id"]


def put_ota(client, room_type_id, external_id="X1", status="confirmed", channel=CHANNEL, **overrides):
    body = {"room_type_id": room_type_id, "check_in": D1.isoformat(), "check_out": D2.isoformat(), "status": status}
    body.update(overrides)
    # None은 필드 누락 검증용
    body = {k: v for k, v in body.items() if v is not None}
    return client.put(f"/demo/ota/{channel}/reservations/{external_id}", json=body)


def post_event(client, event_id="E1", external_id="X1", event_type="created"):
    return client.post(
        f"/ota/{CHANNEL}/events",
        json={"event_id": event_id, "external_id": external_id, "event_type": event_type},
    )


def post_reconcile(client):
    return client.post(f"/ota/{CHANNEL}/reconcile", params={"since": D1.isoformat()})


def inventory_of(client, room_type_id):
    # 페이지와 같은 재고 조회 API로 판정
    response = client.get(f"/room-types/{room_type_id}/inventory", params={"from": D1.isoformat(), "to": D1.isoformat()})
    assert response.status_code == 200
    [row] = response.json()
    return row


def snapshot(client):
    response = client.get("/demo/snapshot")
    assert response.status_code == 200
    return response.json()


def reservation_in(snap, external_id):
    [row] = [r for r in snap["reservations"] if r["external_id"] == external_id]
    return row


def test_데모_모드에서_같은_webhook_20건_동시면_applied_1건이고_sold_1(client, run_concurrently, fetch_scalar):
    # ADR 0004 확인 방법 "같은 이벤트 동시 20건 → channel_events 1행, 예약 1건"
    room_type_id = reset(client)
    assert put_ota(client, room_type_id).status_code == 200

    responses = run_concurrently(20, lambda _: post_event(client))

    assert [r.status_code for r in responses] == [200] * 20
    results = [r.json()["result"] for r in responses]
    assert results.count("applied") == 1
    assert results.count("duplicate") == 19
    assert count(fetch_scalar, "channel_events") == 1
    assert reservation_in(snapshot(client), "X1")["status"] == "confirmed"
    assert inventory_of(client, room_type_id) == {"stay_date": D1.isoformat(), "total": 1, "sold": 1}


def test_데모_모드에서_취소가_생성보다_먼저_오면_최종_cancelled이고_sold_0(client):
    # ADR 0002 확인 방법 "취소가 생성보다 먼저 도착 → 최종 cancelled, 재고 변화 없음"
    room_type_id = reset(client)
    assert put_ota(client, room_type_id, external_id="X2", status="cancelled").status_code == 200

    cancelled = post_event(client, event_id="E2", external_id="X2", event_type="cancelled")
    created = post_event(client, event_id="E1", external_id="X2", event_type="created")

    assert (cancelled.status_code, created.status_code) == (200, 200)
    assert reservation_in(snapshot(client), "X2")["status"] == "cancelled"
    assert inventory_of(client, room_type_id)["sold"] == 0


def test_데모_모드에서_마지막_1실이_팔린_뒤_OTA_판매면_overbooked이고_운영_작업_1건(client):
    # ADR 0003 확인 방법 "재고 0에서 OTA 생성 webhook → overbooked, ops_tasks 1건"
    room_type_id = reset(client)
    app_booking = client.post(
        "/reservations", json={"room_type_id": room_type_id, "check_in": D1.isoformat(), "check_out": D2.isoformat()}
    )
    assert app_booking.status_code == 201
    assert put_ota(client, room_type_id, external_id="X3").status_code == 200

    response = post_event(client, external_id="X3")

    assert response.status_code == 200
    snap = snapshot(client)
    x3 = reservation_in(snap, "X3")
    assert x3["status"] == "overbooked"
    assert [t for t in snap["ops_tasks"] if t["reservation_id"] == x3["id"] and t["type"] == "overbooking"] == [
        {"reservation_id": x3["id"], "type": "overbooking", "status": "open"}
    ]
    assert inventory_of(client, room_type_id) == {"stay_date": D1.isoformat(), "total": 1, "sold": 2}


def test_데모_모드에서_webhook_없이_OTA에만_있으면_대사가_예약_생성하고_sold_1(client):
    # ADR 0005 확인 방법 "OTA에만 있음 → 예약 행 생성, 재고 차감"
    room_type_id = reset(client)
    assert put_ota(client, room_type_id, external_id="X4").status_code == 200
    assert snapshot(client)["reservations"] == []

    response = post_reconcile(client)

    assert response.status_code == 200
    assert response.json() == {"items": [{"external_id": "X4", "kind": "ota_only", "fields": [], "result": "applied"}]}
    assert reservation_in(snapshot(client), "X4")["status"] == "confirmed"
    assert inventory_of(client, room_type_id)["sold"] == 1


@pytest.mark.parametrize("value", [None, "0"], ids=["unset", "zero"])
def test_DEMO_ENABLED가_1이_아니면_OTA_경로는_모의_OTA를_쓰지_않고_500이고_남는_행_없음(client_no_raise, session, room_type_id, fetch_scalar, monkeypatch, value):
    # 승인 방향 "비활성 시 실제 OTA 경로 동작 불변", 요청 시점 확인
    add_inventory(session, room_type_id, D1, total=1)
    assert put_ota(client_no_raise, room_type_id).status_code == 200
    if value is None:
        monkeypatch.delenv("DEMO_ENABLED", raising=False)
    else:
        monkeypatch.setenv("DEMO_ENABLED", value)

    event = post_event(client_no_raise)
    reconciled = post_reconcile(client_no_raise)

    assert (event.status_code, reconciled.status_code) == (500, 500)
    assert count(fetch_scalar, "channel_events") == 0
    assert count(fetch_scalar, "reservations") == 0
    assert sold_of(fetch_scalar, room_type_id, D1) == 0


def test_데모_모드에서도_교체한_OTA_클라이언트가_우선(client, session, room_type_id, fetch_scalar):
    # 컨테이너 pytest는 DEMO_ENABLED=1, 기존 테스트의 override가 모의 OTA보다 우선해야 함
    from app.clients.notifier import get_notifier
    from app.clients.ota import get_ota_client
    from app.main import app

    add_inventory(session, room_type_id, D1, total=1)
    fake = FakeOtaClient()
    fake.set("X1", ota(room_type_id, D1, D2))
    app.dependency_overrides[get_ota_client] = lambda: fake
    app.dependency_overrides[get_notifier] = lambda: FakeNotifier()

    response = post_event(client)

    assert response.status_code == 200
    assert response.json() == {"result": "applied"}
    assert sold_of(fetch_scalar, room_type_id, D1) == 1


def test_reset하면_모의_OTA_예약도_비워져_webhook은_ota_not_found이고_대사는_빈_목록(client, fetch_scalar):
    # 승인 방향 "reset이 모의 OTA 상태도 비움"
    room_type_id = reset(client)
    assert put_ota(client, room_type_id).status_code == 200
    reset(client)

    event = post_event(client)
    reconciled = post_reconcile(client)

    assert event.json() == {"result": "ota_not_found"}
    assert reconciled.json() == {"items": []}
    assert count(fetch_scalar, "reservations") == 0


def test_reset_입력이_잘못되면_모의_OTA_예약_유지(client, session, room_type_id):
    # 롤백 관점: 검증 실패 reset은 모의 OTA도 건드리지 않음
    add_inventory(session, room_type_id, D1, total=1)
    assert put_ota(client, room_type_id).status_code == 200

    response = client.post("/demo/reset", json={"total_rooms": 0, "stay_date": D1.isoformat()})

    assert response.status_code == 422
    assert post_reconcile(client).json() == {
        "items": [{"external_id": "X1", "kind": "ota_only", "fields": [], "result": "applied"}]
    }


def test_reset의_DB_초기화가_실패하면_500이고_모의_OTA_예약_유지(client_no_raise, room_type_id, monkeypatch):
    # 승인된 결정 변경: DB 초기화 성공 후에만 모의 OTA를 비움
    from app.clients.demo_ota import demo_ota_client
    from app.repositories import demo as demo_repo

    assert put_ota(client_no_raise, room_type_id).status_code == 200

    def fail_truncate(session):
        raise RuntimeError("injected truncate failure")

    monkeypatch.setattr(demo_repo, "truncate_all", fail_truncate)

    response = client_no_raise.post("/demo/reset", json={"total_rooms": 1, "stay_date": D1.isoformat()})

    assert response.status_code == 500
    assert demo_ota_client.fetch_reservation(CHANNEL, "X1") == ota(room_type_id, D1, D2)


@pytest.mark.parametrize(
    "overrides",
    [
        {"status": "pending"},
        {"status": "unknown"},
        {"check_out": D1.isoformat()},
        {"check_in": D2.isoformat(), "check_out": D1.isoformat()},
        {"room_type_id": None},
        {"external_id": "X" * 65},
        {"channel": "app"},
        {"channel": "OTA-A"},
    ],
    ids=[
        "status_pending", "status_unknown", "same_day", "reversed",
        "missing_room_type_id", "external_id_65", "channel_app", "channel_bad_chars",
    ],
)
def test_모의_OTA_예약_입력이_잘못되면_422이고_저장_안_함(client, room_type_id, overrides):
    # 입력 검증: ReservationBody 날짜 규칙, OTA 상태 2종, ota_channel, external_id 컬럼 길이
    # room_type_id 키가 있으면 그 값(None은 누락)으로 대체
    response = put_ota(client, overrides.pop("room_type_id", room_type_id), **overrides)

    assert response.status_code == 422
    assert post_reconcile(client).json() == {"items": []}


def test_모의_OTA_예약은_채널별로_분리(client, session, room_type_id, fetch_scalar):
    # 부수효과 관점: 다른 채널의 모의 예약은 조회·목록에 섞이지 않음
    add_inventory(session, room_type_id, D1, total=1)
    assert put_ota(client, room_type_id, channel="ota_b").status_code == 200

    event = post_event(client)
    reconciled = post_reconcile(client)

    assert event.json() == {"result": "ota_not_found"}
    assert reconciled.json() == {"items": []}
    assert sold_of(fetch_scalar, room_type_id, D1) == 0


def test_snapshot은_예약과_운영_작업을_id순으로_반환(client, session, room_type_id):
    # 승인된 응답 모양: reservations, ops_tasks 모두 id 오름차순
    first = add_reservation(session, room_type_id, external_id="X1", check_in=D1, check_out=D2)
    second = add_reservation(session, room_type_id, external_id="X2", check_in=D1, check_out=D2, status="overbooked")
    add_ops_task(session, second)

    assert snapshot(client) == {
        "reservations": [
            {"id": first, "channel": CHANNEL, "external_id": "X1", "status": "confirmed",
             "room_type_id": room_type_id, "check_in": D1.isoformat(), "check_out": D2.isoformat()},
            {"id": second, "channel": CHANNEL, "external_id": "X2", "status": "overbooked",
             "room_type_id": room_type_id, "check_in": D1.isoformat(), "check_out": D2.isoformat()},
        ],
        "ops_tasks": [{"reservation_id": second, "type": "overbooking", "status": "open"}],
    }


def test_DEMO_ENABLED가_1이_아니면_모의_OTA_저장과_snapshot은_404이고_저장_안_함(client, room_type_id, monkeypatch):
    # 승인된 결정: /demo 아래 전부 요청 시점 DEMO_ENABLED 확인
    monkeypatch.delenv("DEMO_ENABLED", raising=False)

    stored = put_ota(client, room_type_id)
    snap = client.get("/demo/snapshot")

    assert (stored.status_code, snap.status_code) == (404, 404)
    monkeypatch.setenv("DEMO_ENABLED", "1")
    assert post_reconcile(client).json() == {"items": []}
