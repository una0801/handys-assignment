from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from app.models import OpsTask, OpsTaskStatus, OpsTaskType


def add_open_task_once(
    session: Session, reservation_id: int, task_type: OpsTaskType, detail: dict
) -> None:
    # 같은 예약에 open 건 있으면 생략, 예약 행 락 안에서 호출해 중복 생성 방지
    exists = session.execute(
        select(OpsTask.id).where(
            OpsTask.reservation_id == reservation_id,
            OpsTask.type == task_type.value,
            OpsTask.status == OpsTaskStatus.OPEN.value,
        )
        .with_for_update()
    ).first()
    if exists:
        return
    session.execute(
        insert(OpsTask).values(
            type=task_type.value,
            reservation_id=reservation_id,
            detail=detail,
            status=OpsTaskStatus.OPEN.value,
        )
    )
