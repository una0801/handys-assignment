"""데모 API: reset 동작, DEMO_ENABLED 차단, 페이지 응답 (승인된 설계 2, 4)"""
import pytest

from tests.helpers import (
    D1,
    D2,
    add_channel_event,
    add_inventory,
    add_ops_task,
    add_reservation,
    add_room_type,
    count,
)

TABLES = ("room_types", "inventory", "reservations", "channel_events", "ops_tasks")


@pytest.fixture(autouse=True)
def demo_enabled(monkeypatch):
    # 요청 시점에 DEMO_ENABLED를 읽으므로 테스트마다 setenv
    monkeypatch.setenv("DEMO_ENABLED", "1")


def seed_all_tables(session, room_type_id):
    other_room_type_id = add_room_type(session, name="deluxe")
    add_inventory(session, room_type_id, D1, total=5, sold=2)
    add_inventory(session, room_type_id, D2, total=5)
    add_inventory(session, other_room_type_id, D1, total=3)
    reservation_id = add_reservation(session, room_type_id)
    add_channel_event(session)
    add_ops_task(session, reservation_id)


def counts(fetch_scalar):
    return {table: count(fetch_scalar, table) for table in TABLES}


def test_reset하면_기존_데이터를_모두_지우고_객실_타입_1개와_재고_1행만_생성(client, session, room_type_id, session_factory, fetch_scalar):
    # 승인된 설계 2: 전체 TRUNCATE 후 객실 타입 1개와 재고 1행
    seed_all_tables(session, room_type_id)

    response = client.post("/demo/reset", json={"total_rooms": 3, "stay_date": D1.isoformat()})

    assert response.status_code == 200
    new_id = response.json()["room_type_id"]
    assert fetch_scalar("SELECT id FROM room_types") == new_id
    assert counts(fetch_scalar) == {
        "room_types": 1, "inventory": 1, "reservations": 0, "channel_events": 0, "ops_tasks": 0,
    }
    row = fetch_scalar("SELECT JSON_ARRAY(room_type_id, stay_date, total, sold) FROM inventory")
    assert row == f'[{new_id}, "{D1.isoformat()}", 3, 0]'


@pytest.mark.parametrize(
    "body",
    [
        {"total_rooms": 0, "stay_date": D1.isoformat()},
        {"total_rooms": 3, "stay_date": "2026-13-01"},
        {"stay_date": D1.isoformat()},
        {"total_rooms": 3},
    ],
    ids=["total_rooms_0", "bad_date", "missing_total_rooms", "missing_stay_date"],
)
def test_reset_입력이_잘못되면_422이고_기존_데이터_유지(client, session, room_type_id, fetch_scalar, body):
    # 승인된 결정: total_rooms 1 이상, 검증 실패 시 TRUNCATE 안 함
    seed_all_tables(session, room_type_id)
    before = counts(fetch_scalar)

    response = client.post("/demo/reset", json=body)

    assert response.status_code == 422
    assert counts(fetch_scalar) == before


@pytest.mark.parametrize("value", [None, "0"], ids=["unset", "zero"])
def test_DEMO_ENABLED가_1이_아니면_demo_경로는_404이고_데이터_유지(client, session, room_type_id, fetch_scalar, monkeypatch, value):
    # 승인된 결정: 요청 시점 확인, "1"만 활성
    if value is None:
        monkeypatch.delenv("DEMO_ENABLED", raising=False)
    else:
        monkeypatch.setenv("DEMO_ENABLED", value)
    seed_all_tables(session, room_type_id)
    before = counts(fetch_scalar)

    reset = client.post("/demo/reset", json={"total_rooms": 3, "stay_date": D1.isoformat()})
    page = client.get("/demo")

    assert reset.status_code == 404
    assert page.status_code == 404
    assert counts(fetch_scalar) == before


def test_같은_클라이언트에서_DEMO_ENABLED를_켜면_404였던_demo가_200(client, monkeypatch):
    # 의도된 404와 라우트 부재 구분, 요청 시점 확인
    monkeypatch.delenv("DEMO_ENABLED", raising=False)
    assert client.get("/demo").status_code == 404

    monkeypatch.setenv("DEMO_ENABLED", "1")
    assert client.get("/demo").status_code == 200


def test_demo_페이지는_200과_HTML_반환(client):
    # 승인된 결정: HTML은 응답 코드와 content-type만
    response = client.get("/demo")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
