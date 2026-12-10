"""테스트 데이터 준비·검증용 text() SQL 헬퍼, 모델 클래스에 의존하지 않음"""
from datetime import timedelta

from sqlalchemy import text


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


def add_inventory_range(session, room_type_id, start, nights, total, sold=0):
    for i in range(nights):
        add_inventory(session, room_type_id, start + timedelta(days=i), total=total, sold=sold)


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


def add_app_reservation(session, room_type_id, check_in, check_out, status="confirmed"):
    return add_reservation(
        session, room_type_id, channel="app", external_id=None,
        check_in=check_in, check_out=check_out, status=status,
    )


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


def sold_of(fetch_scalar, room_type_id, stay_date):
    return fetch_scalar(
        "SELECT sold FROM inventory WHERE room_type_id = :rt AND stay_date = :d",
        {"rt": room_type_id, "d": stay_date},
    )


def status_of(fetch_scalar, reservation_id):
    return fetch_scalar("SELECT status FROM reservations WHERE id = :id", {"id": reservation_id})
