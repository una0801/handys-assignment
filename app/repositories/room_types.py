from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from app.models import RoomType


def insert_room_type(session: Session, name: str) -> int:
    result = session.execute(insert(RoomType).values(name=name))
    return result.inserted_primary_key[0]


def room_type_exists(session: Session, room_type_id: int) -> bool:
    return session.execute(select(RoomType.id).where(RoomType.id == room_type_id)).first() is not None
