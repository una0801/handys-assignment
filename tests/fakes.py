"""OTA 조회 가짜 클라이언트와 DB 오류 주입, app 모듈에 의존하지 않음"""
import re
import threading
from contextlib import contextmanager
from datetime import date

import pymysql
from sqlalchemy import event
from sqlalchemy.exc import OperationalError

INVENTORY_WRITE = re.compile(r"^\s*(UPDATE|INSERT\s+INTO)\s+`?inventory`?\b", re.I)
CHANNEL_EVENT_INSERT = re.compile(r"^\s*INSERT\s+INTO\s+`?channel_events`?\b", re.I)


class FakeOtaClient:
    """OtaClient Protocol 대역: 외부 ID별 응답 순서 지정, 마지막 응답 반복"""

    def __init__(self):
        self._responses = {}
        self._lock = threading.Lock()
        self.calls = []
        # 조회 지연 흉내, 인자는 호출 순번 (0부터)
        self.on_fetch = None

    def set(self, external_id, *responses):
        # 응답: OtaReservation, None(404), 예외 인스턴스
        with self._lock:
            self._responses[external_id] = list(responses)

    def fetch_reservation(self, channel, external_id):
        with self._lock:
            index = len(self.calls)
            self.calls.append((channel, external_id))
            queue = self._responses.get(external_id, [None])
            # 호출 시점 상태 복사, 지연 중 상태가 바뀌어도 이 호출은 옛 값
            response = queue.pop(0) if len(queue) > 1 else queue[0]
        if self.on_fetch:
            self.on_fetch(index)
        if isinstance(response, Exception):
            raise response
        return response


def _to_date(value):
    if isinstance(value, date):
        return value
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return date.fromisoformat(value)
    return None


def param_dates(parameters, executemany):
    rows = parameters if executemany else [parameters]
    dates = []
    for row in rows:
        values = row.values() if isinstance(row, dict) else (row or ())
        dates += [d for d in map(_to_date, values) if d is not None]
    return dates


@contextmanager
def inject_db_error(engine, code, pattern=None, on_date=None, times=1):
    # pattern(None이면 모든 문장)에 맞는 문장을 times회(None이면 무제한) 실패시킴
    remaining = [times]

    def raise_error(conn, cursor, statement, parameters, context, executemany):
        if remaining[0] == 0 or (pattern and not pattern.search(statement)):
            return
        if on_date and on_date not in param_dates(parameters, executemany):
            return
        if remaining[0] is not None:
            remaining[0] -= 1
        raise OperationalError(statement, parameters, pymysql.err.OperationalError(code, "injected"))

    event.listen(engine, "before_cursor_execute", raise_error)
    try:
        yield
    finally:
        event.remove(engine, "before_cursor_execute", raise_error)


@contextmanager
def capture_inventory_writes(engine):
    # inventory 쓰기 문장의 숙박일을 실행 순서대로 기록
    written = []

    def record(conn, cursor, statement, parameters, context, executemany):
        if INVENTORY_WRITE.search(statement):
            written.extend(param_dates(parameters, executemany))

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield written
    finally:
        event.remove(engine, "before_cursor_execute", record)
