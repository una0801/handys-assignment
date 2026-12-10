from fastapi import FastAPI
from sqlalchemy.exc import OperationalError

from app.api.errors import handle_operational_error
from app.api.ota_events import router as ota_events_router
from app.api.reservations import router as reservations_router

app = FastAPI(title="PMS inventory")
app.include_router(reservations_router)
app.include_router(ota_events_router)
app.add_exception_handler(OperationalError, handle_operational_error)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}
