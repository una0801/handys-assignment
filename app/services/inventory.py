from datetime import date

from sqlalchemy.orm import Session

from app.repositories import inventory as inventory_repo
from app.repositories import room_types as room_type_repo


class RoomTypeNotFoundError(Exception):
    pass


def get_inventory(session: Session, room_type_id: int, date_from: date, date_to: date) -> list:
    with session.begin():
        if not room_type_repo.room_type_exists(session, room_type_id):
            raise RoomTypeNotFoundError
        return inventory_repo.list_inventory(session, room_type_id, date_from, date_to)
