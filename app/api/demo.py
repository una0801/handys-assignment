import os
from datetime import date
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db import get_session
from app.services.demo import reset_demo

DEMO_PAGE = Path(__file__).resolve().parent.parent / "static" / "demo.html"


def require_demo_enabled() -> None:
    # 요청 시점에 확인, "1"일 때만 노출
    if os.environ.get("DEMO_ENABLED") != "1":
        raise HTTPException(status.HTTP_404_NOT_FOUND)


router = APIRouter(prefix="/demo", include_in_schema=False, dependencies=[Depends(require_demo_enabled)])


class ResetBody(BaseModel):
    total_rooms: int = Field(ge=1)
    stay_date: date


@router.post("/reset")
def post_reset(body: ResetBody, session: Session = Depends(get_session)) -> dict:
    return {"room_type_id": reset_demo(session, body.total_rooms, body.stay_date)}


@router.get("")
def get_demo_page() -> FileResponse:
    return FileResponse(DEMO_PAGE, media_type="text/html")
