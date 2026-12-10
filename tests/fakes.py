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
OPS_TASK_INSERT = re.compile(r"^\s*INSERT\s+INTO\s+`?ops_tasks`?\b", re.I)


class FakeOtaClient:
    """OtaClient Protocol 대역: 외부 ID별 응답 순서 지정, 마지막 응답 반복"""

    def __init__(self):
        self._responses = {}
        self._lock = threading.Lock()
        self.calls = []
        # 조회 지연 흉내, 인자는 호출 순번 (0부터)
        self.on_fetch = None
        # 목록 응답은 건별 조회와 따로 둠 (목록이 오래된 상황 재현)
        self._list_response = []
        self.list_calls = []

    def set_list(self, response):
        # 응답: OtaReservation 목록 또는 예외 인스턴스
        with self._lock:
            self._list_response = response

    def list_reservations(self, channel, since):
        with self._lock:
            self.list_calls.append((channel, since))
            response = self._list_response
        if isinstance(response, Exception):
            raise response
        return list(response)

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


class FakeNotifier:
    """Notifier Protocol 대역: 호출 기록, 예외 주입, 호출 시점 콜백"""

    def __init__(self, error=None, on_notify=None):
        self.calls = []
        self._lock = threading.Lock()
        self.error = error
        # 호출 시점 DB 상태 확인용, 인자는 notify_overbooking과 같음
        self.on_notify = on_notify

    def notify_overbooking(self, reservation_id, shortages):
        with self._lock:
            self.calls.append((reservation_id, shortages))
        if self.on_notify:
            self.on_notify(reservation_id, shortages)
        if self.error:
            raise self.error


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


@contextmanager
def capture_statements(engine):
    # 실행 문장과 커밋 지점("COMMIT")을 순서대로 기록
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    def record_commit(conn):
        statements.append("COMMIT")

    event.listen(engine, "before_cursor_execute", record)
    event.listen(engine, "commit", record_commit)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", record)
        event.remove(engine, "commit", record_commit)


@contextmanager
def watch_statements(engine, pattern, on_before=None, on_after=None):
    # pattern 문장 실행 전후 콜백, 인자는 (스레드 id, 문장의 날짜 목록)
    def before(conn, cursor, statement, parameters, context, executemany):
        if on_before and pattern.search(statement):
            on_before(threading.get_ident(), param_dates(parameters, executemany))

    def after(conn, cursor, statement, parameters, context, executemany):
        if on_after and pattern.search(statement):
            on_after(threading.get_ident(), param_dates(parameters, executemany))

    event.listen(engine, "before_cursor_execute", before)
    event.listen(engine, "after_cursor_execute", after)
    try:
        yield
    finally:
        event.remove(engine, "before_cursor_execute", before)
        event.remove(engine, "after_cursor_execute", after)
