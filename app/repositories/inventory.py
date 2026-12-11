from datetime import date

from sqlalchemy import insert, select, update
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.orm import Session

from app.models import Inventory


def reserve_room(session: Session, room_type_id: int, stay_date: date) -> bool:
    # 확인과 차감을 한 문장으로, 영향 행 0이면 매진 또는 재고 행 없음 (ADR 0001)
    result = session.execute(
        update(Inventory)
        .where(
            Inventory.room_type_id == room_type_id,
            Inventory.stay_date == stay_date,
            Inventory.sold < Inventory.total,
        )
        .values(sold=Inventory.sold + 1)
    )
    return result.rowcount == 1


def release_room(session: Session, room_type_id: int, stay_date: date) -> None:
    session.execute(
        update(Inventory)
        .where(Inventory.room_type_id == room_type_id, Inventory.stay_date == stay_date)
        .values(sold=Inventory.sold - 1)
    )


def add_sold(session: Session, room_type_id: int, stay_date: date) -> None:
    # OTA 예약은 거절 불가라 조건 없이 증가, 재고 행 없으면 total 0 행 생성 (ADR 0003)
    statement = mysql_insert(Inventory).values(
        room_type_id=room_type_id, stay_date=stay_date, total=0, sold=1
    )
    session.execute(statement.on_duplicate_key_update(sold=Inventory.sold + 1))


def find_shortages(session: Session, room_type_id: int, stay_dates: list[date]) -> list[tuple[date, int]]:
    # 스냅샷이 아닌 최신 값으로 판정, 행은 직전 증가로 이미 잠금 상태
    rows = session.execute(
        select(Inventory.stay_date, Inventory.sold - Inventory.total)
        .where(
            Inventory.room_type_id == room_type_id,
            Inventory.stay_date.in_(stay_dates),
            Inventory.sold > Inventory.total,
        )
        .order_by(Inventory.stay_date)
        .with_for_update()
    )
    return [(stay_date, short) for stay_date, short in rows]


def insert_inventory(session: Session, room_type_id: int, stay_date: date, total: int) -> None:
    session.execute(insert(Inventory).values(room_type_id=room_type_id, stay_date=stay_date, total=total, sold=0))


def list_inventory(session: Session, room_type_id: int, date_from: date, date_to: date) -> list:
    # 조회 표시용 일반 SELECT, 재고 판단에 쓰지 않음
    return session.execute(
        select(Inventory.stay_date, Inventory.total, Inventory.sold)
        .where(Inventory.room_type_id == room_type_id, Inventory.stay_date.between(date_from, date_to))
        .order_by(Inventory.stay_date)
    ).all()
