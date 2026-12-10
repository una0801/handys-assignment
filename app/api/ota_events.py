from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.clients.notifier import Notifier, get_notifier
from app.clients.ota import OtaClient, OtaLookupError, get_ota_client
from app.db import get_session
from app.domain import OtaEvent
from app.models import APP_CHANNEL, ChannelEvent
from app.services.ota_events import apply_ota_event

router = APIRouter(prefix="/ota")

# 길이 제한은 channel_events 컬럼 정의 한 곳에서 가져옴
_COLUMN = ChannelEvent.__table__.c


class OtaEventBody(BaseModel):
    event_id: str = Field(max_length=_COLUMN.event_id.type.length)
    external_id: str = Field(max_length=_COLUMN.external_id.type.length)
    event_type: str = Field(max_length=_COLUMN.event_type.type.length)


@router.post("/{channel}/events")
def post_ota_event(
    channel: Annotated[str, Path(max_length=_COLUMN.channel.type.length, pattern=r"^[a-z0-9_]+$")],
    body: OtaEventBody,
    session: Session = Depends(get_session),
    ota_client: OtaClient = Depends(get_ota_client),
    notifier: Notifier = Depends(get_notifier),
) -> dict:
    if channel == APP_CHANNEL:
        # 자체 앱 예약은 OTA 경로로 받지 않음
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "invalid channel")
    event = OtaEvent(channel, body.event_id, body.external_id, body.event_type)
    try:
        outcome = apply_ota_event(session, event, ota_client, notifier)
    except OtaLookupError:
        # OTA 재전송에 맡김 (ADR 0002)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "ota lookup failed")
    return {"result": outcome.value}
