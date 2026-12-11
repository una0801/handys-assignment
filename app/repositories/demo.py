from sqlalchemy import text
from sqlalchemy.orm import Session

from app.models import Base


def truncate_all(session: Session) -> None:
    # FK 검사 끄고 전체 TRUNCATE, 풀에 돌아가는 연결에 설정이 남지 않게 복구
    session.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
    try:
        for table in Base.metadata.sorted_tables:
            session.execute(text(f"TRUNCATE TABLE `{table.name}`"))
    finally:
        session.execute(text("SET FOREIGN_KEY_CHECKS = 1"))
