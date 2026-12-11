from fastapi import Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError

from app.db_errors import is_retryable
from app.domain import RoomTypeNotFoundError


def handle_operational_error(request: Request, exc: OperationalError) -> JSONResponse:
    # PyMySQL은 CHECK 위반(3819)도 OperationalError라 클래스 대신 errno로 판정
    if is_retryable(exc):
        return JSONResponse({"detail": "retry later"}, status_code=503)
    raise exc


def handle_room_type_not_found(request: Request, exc: RoomTypeNotFoundError) -> JSONResponse:
    # 재고 조회·예약 생성이 같은 404와 문구를 쓰도록 한 곳에서 처리
    return JSONResponse({"detail": "room type not found"}, status_code=404)
