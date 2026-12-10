from datetime import date

from sqlalchemy import update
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
