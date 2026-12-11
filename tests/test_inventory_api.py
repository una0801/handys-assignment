"""재고 조회 API: from·to 양 끝 포함, 행 없는 날짜 생략 (승인된 설계 3)"""
import pytest

from tests.helpers import D1, D2, D3, D4, add_inventory, add_room_type


def get_inventory(client, room_type_id, params):
    return client.get(f"/room-types/{room_type_id}/inventory", params=params)


def test_기간_안의_재고만_날짜순으로_반환하고_다른_객실_타입은_제외(client, session, room_type_id):
    # 양 끝 포함 경계와 다른 객실 타입 제외
    other_room_type_id = add_room_type(session, name="deluxe")
    add_inventory(session, room_type_id, D3, total=5, sold=3)
    add_inventory(session, room_type_id, D1, total=5, sold=1)
    add_inventory(session, room_type_id, D2, total=5, sold=2)
    add_inventory(session, room_type_id, D4, total=5, sold=4)
    add_inventory(session, other_room_type_id, D2, total=9, sold=9)

    response = get_inventory(client, room_type_id, {"from": D2.isoformat(), "to": D3.isoformat()})

    assert response.status_code == 200
    assert response.json() == [
        {"stay_date": D2.isoformat(), "total": 5, "sold": 2},
        {"stay_date": D3.isoformat(), "total": 5, "sold": 3},
    ]


def test_from과_to가_같으면_그_날짜_1행_반환(client, session, room_type_id):
    # 데모 페이지 호출 형태, from == to는 422 아님
    add_inventory(session, room_type_id, D1, total=3, sold=1)

    response = get_inventory(client, room_type_id, {"from": D1.isoformat(), "to": D1.isoformat()})

    assert response.status_code == 200
    assert response.json() == [{"stay_date": D1.isoformat(), "total": 3, "sold": 1}]


def test_기간_안에_재고_행이_없으면_200과_빈_목록(client, session, room_type_id):
    # 승인된 결정: 재고 행 없는 날짜는 생략
    add_inventory(session, room_type_id, D4, total=3)

    response = get_inventory(client, room_type_id, {"from": D1.isoformat(), "to": D3.isoformat()})

    assert response.status_code == 200
    assert response.json() == []


def test_없는_객실_타입이면_404(client):
    response = get_inventory(client, 999999, {"from": D1.isoformat(), "to": D2.isoformat()})

    assert response.status_code == 404
    assert response.json() == {"detail": "room type not found"}


def test_from이_to보다_늦으면_422(client, room_type_id):
    response = get_inventory(client, room_type_id, {"from": D2.isoformat(), "to": D1.isoformat()})

    assert response.status_code == 422


@pytest.mark.parametrize(
    "params",
    [{"to": "2026-12-25"}, {"from": "2026-12-24"}, {"from": "2026-12-24", "to": "2026/12/25"}],
    ids=["missing_from", "missing_to", "bad_format"],
)
def test_from이나_to가_없거나_형식이_틀리면_422(client, room_type_id, params):
    # 승인된 결정: from, to 둘 다 필수
    response = get_inventory(client, room_type_id, params)

    assert response.status_code == 422
