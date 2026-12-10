from sqlalchemy import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db_errors import DUPLICATE_ENTRY
from app.domain import OtaEvent
from app.models import ChannelEvent


def insert_channel_event(session: Session, event: OtaEvent) -> bool:
    # 1062만 중복으로 판정, 그 외 무결성 오류는 그대로 (ADR 0004)
    try:
        session.execute(
            insert(ChannelEvent).values(
                channel=event.channel,
                event_id=event.event_id,
                external_id=event.external_id,
                event_type=event.event_type,
            )
        )
    except IntegrityError as exc:
        if exc.orig.args[0] != DUPLICATE_ENTRY:
            raise
        return False
    return True
