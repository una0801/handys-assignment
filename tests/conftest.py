import os
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from tests.helpers import add_room_type

# compose 안은 환경변수(db:3306), 로컬은 기본값
TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "mysql+pymysql://pms:pms@127.0.0.1:3307/pms_test"
)
# app import 전에 지정, 모듈 엔진이 쓰여도 운영 DB에 닿지 않게
os.environ["DATABASE_URL"] = TEST_DATABASE_URL


@pytest.fixture(scope="session")
def engine():
    # 운영 DB 삭제 방지
    database = make_url(TEST_DATABASE_URL).database or ""
    assert database.endswith("_test"), f"테스트 DB가 아님: {database}"

    from app.models import Base

    # 동시 요청 50건이 풀 대기로 직렬화되지 않게
    eng = create_engine(TEST_DATABASE_URL, pool_size=60, max_overflow=0, pool_pre_ping=True)
    # 메타데이터 잠금 무한 대기 방지 (기본 31536000초)
    event.listen(eng, "connect", lambda dbapi_conn, _: dbapi_conn.cursor().execute("SET SESSION lock_wait_timeout = 10"))
    Base.metadata.drop_all(eng)
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture(autouse=True)
def clean_tables(engine):
    # 시작 전 TRUNCATE (DELETE 잔여 인덱스 행의 gap 잠금 방지), 실패 데이터는 남겨 확인 가능
    from app.models import Base

    with engine.connect() as conn:
        conn.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
        try:
            for table in Base.metadata.sorted_tables:
                conn.execute(text(f"TRUNCATE TABLE `{table.name}`"))
        finally:
            conn.execute(text("SET FOREIGN_KEY_CHECKS = 1"))


@pytest.fixture
def session_factory(engine):
    return sessionmaker(bind=engine, expire_on_commit=False)


@pytest.fixture
def session(session_factory):
    with session_factory() as s:
        yield s


@pytest.fixture
def room_type_id(session):
    return add_room_type(session)


@contextmanager
def _test_client(session_factory, raise_server_exceptions):
    # API 세션 의존성을 테스트 엔진 세션으로 교체
    from fastapi.testclient import TestClient

    from app.db import get_session
    from app.main import app

    def override():
        with session_factory() as s:
            yield s

    app.dependency_overrides[get_session] = override
    try:
        with TestClient(app, raise_server_exceptions=raise_server_exceptions) as c:
            yield c
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
def client(session_factory):
    with _test_client(session_factory, raise_server_exceptions=True) as c:
        yield c


@pytest.fixture
def client_no_raise(session_factory):
    # 처리되지 않은 예외를 500 응답으로 받기 위함
    with _test_client(session_factory, raise_server_exceptions=False) as c:
        yield c


@pytest.fixture
def fetch_scalar(session_factory):
    # 검증 조회는 매번 새 세션, REPEATABLE READ 스냅샷에 갇히지 않게
    def fetch(sql, params=None):
        with session_factory() as s:
            return s.execute(text(sql), params or {}).scalar_one()

    return fetch


@pytest.fixture
def run_concurrently():
    # Barrier로 동시 출발, 스레드 예외는 결과로 반환
    def run(n, fn):
        barrier = threading.Barrier(n, timeout=30)

        def worker(i):
            barrier.wait()
            try:
                return fn(i)
            except Exception as exc:
                return exc

        with ThreadPoolExecutor(max_workers=n) as pool:
            return list(pool.map(worker, range(n)))

    return run
