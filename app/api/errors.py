from fastapi import Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError

from app.db_errors import is_retryable


def handle_operational_error(request: Request, exc: OperationalError) -> JSONResponse:
    # PyMySQL은 CHECK 위반(3819)도 OperationalError라 클래스 대신 errno로 판정
    if is_retryable(exc):
        return JSONResponse({"detail": "retry later"}, status_code=503)
    raise exc
