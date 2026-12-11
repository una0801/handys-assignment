from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models import Base, OpsTask, Reservation


def truncate_all(session: Session) -> None:
    # FK 검사 끄고 전체 TRUNCATE, 풀에 돌아가는 연결에 설정이 남지 않게 복구
    session.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
    try:
        for table in Base.metadata.sorted_tables:
            session.execute(text(f"TRUNCATE TABLE `{table.name}`"))
    finally:
        session.execute(text("SET FOREIGN_KEY_CHECKS = 1"))


def list_reservations(session: Session) -> list:
    return session.execute(
        select(
            Reservation.id,
            Reservation.channel,
            Reservation.external_id,
            Reservation.status,
            Reservation.room_type_id,
            Reservation.check_in,
            Reservation.check_out,
        ).order_by(Reservation.id)
    ).all()


def list_ops_tasks(session: Session) -> list:
    return session.execute(
        select(OpsTask.reservation_id, OpsTask.type, OpsTask.status).order_by(OpsTask.id)
    ).all()
