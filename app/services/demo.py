from datetime import date

from sqlalchemy.orm import Session

from app.repositories import demo as demo_repo
from app.repositories import inventory as inventory_repo
from app.repositories import room_types as room_type_repo


def reset_demo(session: Session, total_rooms: int, stay_date: date) -> int:
    with session.begin():
        # TRUNCATE는 DDL이라 암묵 커밋, 이후 INSERT만 한 트랜잭션
        demo_repo.truncate_all(session)
        room_type_id = room_type_repo.insert_room_type(session, "demo")
        inventory_repo.insert_inventory(session, room_type_id, stay_date, total_rooms)
        return room_type_id
