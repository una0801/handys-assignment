from fastapi import Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError

LOCK_WAIT_TIMEOUT = 1205
DEADLOCK = 1213


def handle_operational_error(request: Request, exc: OperationalError) -> JSONResponse:
    # PyMySQL은 CHECK 위반(3819)도 OperationalError라 클래스 대신 errno로 판정
    if exc.orig.args[0] in (LOCK_WAIT_TIMEOUT, DEADLOCK):
        return JSONResponse({"detail": "retry later"}, status_code=503)
    raise exc
