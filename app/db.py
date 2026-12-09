import os

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

engine = create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)

# 커밋은 서비스의 with session.begin() 한 곳에서만
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)
