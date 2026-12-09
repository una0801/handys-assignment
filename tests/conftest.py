import os
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

# compose 안은 환경변수(db:3306), 로컬은 기본값
TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "mysql+pymysql://pms:pms@127.0.0.1:3307/pms_test"
)


@pytest.fixture(scope="session")
def engine():
    # 운영 DB 삭제 방지
    database = make_url(TEST_DATABASE_URL).database or ""
    assert database.endswith("_test"), f"테스트 DB가 아님: {database}"

    from app.models import Base

    # 동시 요청 50건이 풀 대기로 직렬화되지 않게
    eng = create_engine(TEST_DATABASE_URL, pool_size=60, max_overflow=0, pool_pre_ping=True)
    Base.metadata.drop_all(eng)
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture(autouse=True)
def clean_tables(engine):
    # 시작 전 삭제, 실패한 테스트 데이터는 남겨 확인 가능
    from app.models import Base

    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(text(f"DELETE FROM `{table.name}`"))


@pytest.fixture
def session_factory(engine):
    return sessionmaker(bind=engine, expire_on_commit=False)


@pytest.fixture
def session(session_factory):
    with session_factory() as s:
        yield s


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
