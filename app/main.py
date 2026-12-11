from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy.exc import OperationalError

from app.api.demo import router as demo_router
from app.api.errors import handle_operational_error, handle_room_type_not_found
from app.api.inventory import router as inventory_router
from app.api.ota_events import router as ota_events_router
from app.api.reservations import router as reservations_router
from app.db import engine
from app.domain import RoomTypeNotFoundError
from app.models import Base


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 없는 테이블만 생성, 기존 테이블·데이터는 그대로
    Base.metadata.create_all(engine)
    yield


app = FastAPI(title="PMS inventory", lifespan=lifespan)
app.include_router(reservations_router)
app.include_router(ota_events_router)
app.include_router(inventory_router)
app.include_router(demo_router)
app.add_exception_handler(OperationalError, handle_operational_error)
app.add_exception_handler(RoomTypeNotFoundError, handle_room_type_not_found)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}
