from datetime import date

from sqlalchemy import update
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
