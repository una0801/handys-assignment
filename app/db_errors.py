from sqlalchemy.exc import OperationalError

# MySQL 오류 번호, 판정은 클래스 대신 errno로 (PyMySQL은 CHECK 위반도 OperationalError)
DUPLICATE_ENTRY = 1062
LOCK_WAIT_TIMEOUT = 1205
DEADLOCK = 1213


def is_retryable(exc: OperationalError) -> bool:
    # 락 대기 초과·데드락만 재시도 대상
    return exc.orig.args[0] in (LOCK_WAIT_TIMEOUT, DEADLOCK)
