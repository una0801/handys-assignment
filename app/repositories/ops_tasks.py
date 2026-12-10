from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.orm import Session

from app.models import OpsTask, OpsTaskStatus, OpsTaskType


def add_open_task_once(
    session: Session, reservation_id: int, task_type: OpsTaskType, detail: dict
) -> None:
    statement = mysql_insert(OpsTask).values(
        type=task_type.value,
        reservation_id=reservation_id,
        detail=detail,
        status=OpsTaskStatus.OPEN.value,
    )
    # 처리 중 작업 판단은 스냅샷이 아닌 UNIQUE(uq_ops_tasks_open)에 맡김
    session.execute(statement.on_duplicate_key_update(id=OpsTask.id))
