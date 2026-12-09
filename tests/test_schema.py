"""테이블 제약 테스트: ADR 0001~0004의 최종 방어선을 DB 수준에서 고정"""
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

DUP_ENTRY = 1062
BAD_NULL = 1048
NO_REFERENCED_ROW = 1452
CHECK_VIOLATED = 3819


def errno(exc_info):
    return exc_info.value.orig.args[0]


def add_room_type(session, name="standard"):
    session.execute(text("INSERT INTO room_types (name) VALUES (:name)"), {"name": name})
    room_type_id = session.execute(text("SELECT LAST_INSERT_ID()")).scalar_one()
    session.commit()
    return room_type_id


def add_inventory(session, room_type_id, stay_date="2026-12-24", total=1, sold=0):
    session.execute(
        text(
            "INSERT INTO inventory (room_type_id, stay_date, total, sold) "
            "VALUES (:rt, :d, :total, :sold)"
        ),
        {"rt": room_type_id, "d": stay_date, "total": total, "sold": sold},
    )
    session.commit()


def add_reservation(
    session,
    room_type_id,
    channel="ota_a",
    external_id="X1",
    check_in="2026-12-24",
    check_out="2026-12-25",
    status="confirmed",
):
    session.execute(
        text(
            "INSERT INTO reservations "
            "(room_type_id, channel, external_id, check_in, check_out, status) "
            "VALUES (:rt, :ch, :ext, :ci, :co, :st)"
        ),
        {
            "rt": room_type_id,
            "ch": channel,
            "ext": external_id,
            "ci": check_in,
            "co": check_out,
            "st": status,
        },
    )
    reservation_id = session.execute(text("SELECT LAST_INSERT_ID()")).scalar_one()
    session.commit()
    return reservation_id


def add_channel_event(session, channel="ota_a", event_id="E1", external_id="X1", event_type="created"):
    session.execute(
        text(
            "INSERT INTO channel_events (channel, event_id, external_id, event_type) "
            "VALUES (:ch, :ev, :ext, :type)"
        ),
        {"ch": channel, "ev": event_id, "ext": external_id, "type": event_type},
    )
    session.commit()


def add_ops_task(session, reservation_id, type_="overbooking", status="open"):
    session.execute(
        text(
            "INSERT INTO ops_tasks (type, reservation_id, detail, status) "
            "VALUES (:type, :rid, '{}', :status)"
        ),
        {"type": type_, "rid": reservation_id, "status": status},
    )
    session.commit()


@pytest.fixture
def room_type_id(session):
    return add_room_type(session)


# 외부 ID 비교: 대소문자, 끝 공백 (utf8mb4_0900_bin은 NO PAD)
DISTINCT_ID_PAIRS = pytest.mark.parametrize(
    "first, second", [("abc", "ABC"), ("abc", "abc ")], ids=["case", "trailing_space"]
)


# inventory

def test_재고_sold를_0_미만으로_줄이는_UPDATE는_거부(session, room_type_id, fetch_scalar):
    # ADR 0003: CHECK (sold >= 0)만 유지 (이중 복구 방지)
    add_inventory(session, room_type_id, total=1, sold=0)

    with pytest.raises(DBAPIError) as exc:
        session.execute(text("UPDATE inventory SET sold = sold - 1"))
    session.rollback()

    assert errno(exc) == CHECK_VIOLATED
    assert fetch_scalar("SELECT sold FROM inventory") == 0


def test_sold가_total을_넘는_값도_저장됨(session, room_type_id, fetch_scalar):
    # ADR 0003: sold <= total 제거, sold는 실제 약속한 방 수
    add_inventory(session, room_type_id, total=1, sold=1)

    session.execute(text("UPDATE inventory SET sold = sold + 1"))
    session.commit()

    assert fetch_scalar("SELECT sold FROM inventory") == 2


def test_같은_객실_타입과_날짜의_재고_행_중복은_거부(session, room_type_id):
    # ADR 0001: PK (room_type_id, stay_date)
    add_inventory(session, room_type_id, stay_date="2026-12-24")

    with pytest.raises(DBAPIError) as exc:
        add_inventory(session, room_type_id, stay_date="2026-12-24")

    assert errno(exc) == DUP_ENTRY


def test_같은_객실_타입의_다른_날짜는_각각_저장됨(session, room_type_id, fetch_scalar):
    # ADR 0001: PK가 room_type_id 단독이 아님
    add_inventory(session, room_type_id, stay_date="2026-12-24")
    add_inventory(session, room_type_id, stay_date="2026-12-25")

    assert fetch_scalar("SELECT COUNT(*) FROM inventory") == 2


def test_재고_total_음수는_거부(session, room_type_id):
    # 승인된 결정: CHECK (total >= 0)
    with pytest.raises(DBAPIError) as exc:
        add_inventory(session, room_type_id, total=-1)

    assert errno(exc) == CHECK_VIOLATED


def test_재고가_0실인_날짜도_저장됨(session, room_type_id, fetch_scalar):
    # total 음수 거부의 허용 짝, ADR 0003 재고 0 상황의 전제
    add_inventory(session, room_type_id, total=0)

    assert fetch_scalar("SELECT COUNT(*) FROM inventory") == 1


# reservations

def test_같은_채널의_같은_외부_예약번호는_거부(session, room_type_id):
    # ADR 0002: (channel, external_id) 행 확보 (ON DUPLICATE KEY)
    add_reservation(session, room_type_id, channel="ota_a", external_id="X1")

    with pytest.raises(DBAPIError) as exc:
        add_reservation(session, room_type_id, channel="ota_a", external_id="X1")

    assert errno(exc) == DUP_ENTRY


def test_자체_앱_예약은_외부_예약번호_없이_여러_건_저장됨(session, room_type_id, fetch_scalar):
    # 정의안: external_id 자체 앱은 NULL
    add_reservation(session, room_type_id, channel="app", external_id=None)
    add_reservation(session, room_type_id, channel="app", external_id=None)

    assert fetch_scalar("SELECT COUNT(*) FROM reservations") == 2


def test_다른_채널의_같은_외부_예약번호는_각각_저장됨(session, room_type_id, fetch_scalar):
    # UNIQUE(channel, external_id) 허용 쪽
    add_reservation(session, room_type_id, channel="ota_a", external_id="X1")
    add_reservation(session, room_type_id, channel="ota_b", external_id="X1")

    assert fetch_scalar("SELECT COUNT(*) FROM reservations") == 2


@DISTINCT_ID_PAIRS
def test_대소문자나_끝_공백만_다른_외부_예약번호는_각각_저장됨(session, room_type_id, fetch_scalar, first, second):
    # 승인된 결정: external_id utf8mb4_0900_bin
    add_reservation(session, room_type_id, channel="ota_a", external_id=first)
    add_reservation(session, room_type_id, channel="ota_a", external_id=second)

    assert fetch_scalar("SELECT COUNT(*) FROM reservations") == 2


@pytest.mark.parametrize(
    "channel, external_id",
    [("ota_a", None), ("app", "X1")],
    ids=["ota_without_external_id", "app_with_external_id"],
)
def test_채널과_외부_예약번호_유무가_맞지_않으면_거부(session, room_type_id, channel, external_id):
    # 승인된 결정: CHECK ((channel = 'app') = (external_id IS NULL)), 허용 짝은 위 저장 테스트
    with pytest.raises(DBAPIError) as exc:
        add_reservation(session, room_type_id, channel=channel, external_id=external_id)

    assert errno(exc) == CHECK_VIOLATED


@pytest.mark.parametrize(
    "check_in, check_out",
    [("2026-12-24", "2026-12-24"), ("2026-12-25", "2026-12-24")],
    ids=["same_day", "reversed"],
)
def test_체크아웃이_체크인보다_늦지_않으면_거부(session, room_type_id, check_in, check_out):
    # 승인된 결정: CHECK (check_in < check_out), 허용 짝은 1박 예약 저장 테스트
    with pytest.raises(DBAPIError) as exc:
        add_reservation(session, room_type_id, check_in=check_in, check_out=check_out)

    assert errno(exc) == CHECK_VIOLATED


def test_pending_예약은_객실과_날짜_없이_저장됨(session, fetch_scalar):
    # ADR 0002 1단계: OTA 조회 전이라 객실·날짜 모름, 같은 문장 반복은 행 1개
    upsert = text(
        "INSERT INTO reservations (channel, external_id, status) "
        "VALUES ('ota_a', 'X1', 'pending') ON DUPLICATE KEY UPDATE id = id"
    )
    session.execute(upsert)
    session.commit()
    session.execute(upsert)
    session.commit()

    assert fetch_scalar("SELECT COUNT(*) FROM reservations") == 1


@pytest.mark.parametrize("missing", ["room_type_id", "check_in", "check_out"])
def test_pending이_아닌_예약은_객실이나_날짜가_없으면_거부(session, room_type_id, missing):
    # 승인된 결정: pending 외 상태는 room_type_id, check_in, check_out 모두 필수
    values = {"room_type_id": room_type_id, "check_in": "2026-12-24", "check_out": "2026-12-25"}
    values[missing] = None

    with pytest.raises(DBAPIError) as exc:
        add_reservation(session, status="confirmed", **values)

    assert errno(exc) == CHECK_VIOLATED


# channel_events

def test_같은_채널의_같은_이벤트_ID_수신_기록은_거부(session):
    # ADR 0004: UNIQUE(channel, event_id) + 일반 INSERT, 1062만 중복 처리
    add_channel_event(session, channel="ota_a", event_id="E1")

    with pytest.raises(DBAPIError) as exc:
        add_channel_event(session, channel="ota_a", event_id="E1")

    assert errno(exc) == DUP_ENTRY


def test_다른_채널의_같은_이벤트_ID는_각각_저장됨(session, fetch_scalar):
    # UNIQUE(channel, event_id) 허용 쪽
    add_channel_event(session, channel="ota_a", event_id="E1")
    add_channel_event(session, channel="ota_b", event_id="E1")

    assert fetch_scalar("SELECT COUNT(*) FROM channel_events") == 2


def test_이벤트_ID_없는_수신_기록은_거부(session):
    # ADR 0004 도출: event_id NULL이면 UNIQUE로 중복을 막지 못함
    with pytest.raises(DBAPIError) as exc:
        add_channel_event(session, event_id=None)

    assert errno(exc) == BAD_NULL


@DISTINCT_ID_PAIRS
def test_대소문자나_끝_공백만_다른_이벤트_ID는_각각_저장됨(session, fetch_scalar, first, second):
    # 승인된 결정: event_id utf8mb4_0900_bin
    add_channel_event(session, channel="ota_a", event_id=first)
    add_channel_event(session, channel="ota_a", event_id=second)

    assert fetch_scalar("SELECT COUNT(*) FROM channel_events") == 2


def test_이벤트_유형은_임의_문자열도_저장됨(session, fetch_scalar):
    # 승인된 결정: event_type 자유 문자열 (webhook은 신호로만 사용)
    add_channel_event(session, event_type="any.future_type")

    assert fetch_scalar("SELECT event_type FROM channel_events") == "any.future_type"


# channel 값

def test_목록에_없던_채널의_예약과_이벤트도_저장됨(session, room_type_id, fetch_scalar):
    # 승인된 결정: channel 값 목록은 DB에서 고정 안 함
    add_reservation(session, room_type_id, channel="ota_new", external_id="X1")
    add_channel_event(session, channel="ota_new", event_id="E1")

    assert fetch_scalar("SELECT COUNT(*) FROM reservations WHERE channel = 'ota_new'") == 1
    assert fetch_scalar("SELECT COUNT(*) FROM channel_events WHERE channel = 'ota_new'") == 1


# 상태값 컬럼

STATE_VALUES = [
    ("reservations", "status", "pending"),
    ("reservations", "status", "confirmed"),
    ("reservations", "status", "overbooked"),
    ("reservations", "status", "cancelled"),
    ("ops_tasks", "type", "overbooking"),
    ("ops_tasks", "type", "reconcile_mismatch"),
    ("ops_tasks", "status", "open"),
    ("ops_tasks", "status", "done"),
]

STATE_COLUMNS = [
    ("reservations", "status"),
    ("ops_tasks", "type"),
    ("ops_tasks", "status"),
]


def insert_with_state(session, room_type_id, table, column, value):
    if table == "reservations":
        add_reservation(session, room_type_id, status=value)
        return
    reservation_id = add_reservation(session, room_type_id)
    if column == "type":
        add_ops_task(session, reservation_id, type_=value)
    else:
        add_ops_task(session, reservation_id, status=value)


@pytest.mark.parametrize("table, column, value", STATE_VALUES)
def test_정의된_상태값은_모두_저장됨(session, room_type_id, fetch_scalar, table, column, value):
    # 정의안 status 4종, ADR 0003 ops_tasks type·status
    insert_with_state(session, room_type_id, table, column, value)

    assert fetch_scalar(f"SELECT COUNT(*) FROM {table}") == 1


@pytest.mark.parametrize("table, column", STATE_COLUMNS)
def test_정의_외_상태값은_거부(session, room_type_id, table, column):
    # 승인된 결정: VARCHAR + CHECK (... IN (...))
    with pytest.raises(DBAPIError) as exc:
        insert_with_state(session, room_type_id, table, column, "zz")

    assert errno(exc) == CHECK_VIOLATED


# FK

def test_없는_객실_타입의_재고는_거부(session):
    # 승인된 결정: inventory.room_type_id FK
    with pytest.raises(DBAPIError) as exc:
        add_inventory(session, room_type_id=999999)

    assert errno(exc) == NO_REFERENCED_ROW


def test_없는_객실_타입의_예약은_거부(session):
    # 승인된 결정: reservations.room_type_id FK
    with pytest.raises(DBAPIError) as exc:
        add_reservation(session, room_type_id=999999)

    assert errno(exc) == NO_REFERENCED_ROW


def test_없는_예약의_운영_작업은_거부(session):
    # 승인된 결정: ops_tasks.reservation_id FK
    with pytest.raises(DBAPIError) as exc:
        add_ops_task(session, reservation_id=999999)

    assert errno(exc) == NO_REFERENCED_ROW


# 시각 컬럼

@pytest.mark.parametrize("table, column", [("channel_events", "received_at"), ("ops_tasks", "created_at")])
def test_시각_컬럼을_지정하지_않으면_DB가_채움(session, room_type_id, fetch_scalar, table, column):
    # 승인된 결정: DEFAULT CURRENT_TIMESTAMP, NOT NULL이라 기본값 없으면 서비스 INSERT 실패
    if table == "channel_events":
        add_channel_event(session)
    else:
        add_ops_task(session, add_reservation(session, room_type_id))

    assert fetch_scalar(f"SELECT {column} FROM {table}") is not None
