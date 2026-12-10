"""대사 API: 응답 모양과 응답 코드 (판정·반영 검증은 서비스 테스트, ADR 0005)"""
import pytest

from tests.fakes import FakeNotifier, FakeOtaClient
from tests.helpers import CHANNEL, D1, D2, D3, D4, D5, add_inventory, add_reservation, count, ota


@pytest.fixture
def fake():
    return FakeOtaClient()


def post_reconcile(client, fake, params, channel=CHANNEL):
    # 가짜 OTA 클라이언트·notifier 주입, client 픽스처 종료 시 override 정리
    from app.clients.notifier import get_notifier
    from app.clients.ota import get_ota_client
    from app.main import app

    app.dependency_overrides[get_ota_client] = lambda: fake
    app.dependency_overrides[get_notifier] = lambda: FakeNotifier()
    return client.post(f"/ota/{channel}/reconcile", params=params)


def test_불일치가_섞여_있으면_200이고_건별_종류와_결과를_external_id_순으로(client, session, room_type_id, fake, fetch_scalar):
    # ADR 0005 확인 방법 "건별 종류와 결과", 결정 "처리 순서는 external_id 오름차순"
    from app.clients.ota import OtaLookupError

    add_inventory(session, room_type_id, D1, total=1, sold=1)
    add_inventory(session, room_type_id, D2, total=1)
    add_inventory(session, room_type_id, D3, total=1)
    add_reservation(session, room_type_id, external_id="X2", check_in=D1, check_out=D2)
    add_reservation(session, room_type_id, external_id="X4", check_in=D4, check_out=D5)
    x1 = ota(room_type_id, D2, D3, external_id="X1")
    x3 = ota(room_type_id, D3, D4, external_id="X3")
    # 목록 순서를 섞어 응답 순서가 external_id 기준인지 확인
    fake.set_list([ota(room_type_id, D4, D5, external_id="X4"), x3, x1])
    fake.set("X1", x1)
    fake.set("X2", None)
    fake.set("X3", OtaLookupError("timeout"))

    response = post_reconcile(client, fake, {"since": D1.isoformat()})

    assert response.status_code == 200
    assert response.json() == {
        "items": [
            {"external_id": "X1", "kind": "ota_only", "fields": [], "result": "applied"},
            {"external_id": "X2", "kind": "pms_only", "fields": [], "result": "reconcile_mismatch"},
            {"external_id": "X3", "kind": "ota_only", "fields": [], "result": "failed"},
        ]
    }


def test_불일치가_없으면_200이고_빈_목록(client, session, room_type_id, fake):
    # ADR 0005 확인 방법 "불일치 없으면 빈 목록"
    add_reservation(session, room_type_id, check_in=D1, check_out=D2)
    fake.set_list([ota(room_type_id, D1, D2)])

    response = post_reconcile(client, fake, {"since": D1.isoformat()})

    assert response.status_code == 200
    assert response.json() == {"items": []}


@pytest.mark.parametrize("params", [{}, {"since": "2026-13-01"}, {"since": "2026/12/24"}], ids=["missing", "month_13", "slash"])
def test_since가_없거나_형식이_틀리면_422(client, fake, params):
    # ADR 0005 확인 방법 "since 누락·형식 오류 → 422"
    response = post_reconcile(client, fake, params)

    assert response.status_code == 422
    assert fake.list_calls == []


@pytest.mark.parametrize("channel", ["app", "OTA-A"])
def test_channel이_app이거나_허용_문자_밖이면_422(client, fake, channel):
    # ADR 0005 확인 방법 "channel 오류 → 422", ADR 0002 channel 허용 문자
    response = post_reconcile(client, fake, {"since": D1.isoformat()}, channel=channel)

    assert response.status_code == 422
    assert fake.list_calls == []


def test_OTA_목록_조회_실패면_503이고_이벤트_없음(client, fake, fetch_scalar):
    # ADR 0005 확인 방법 "목록 조회 실패 → 503"
    from app.clients.ota import OtaLookupError

    fake.set_list(OtaLookupError("timeout"))

    response = post_reconcile(client, fake, {"since": D1.isoformat()})

    assert response.status_code == 503
    assert count(fetch_scalar, "channel_events") == 0
