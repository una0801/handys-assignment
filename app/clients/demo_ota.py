import threading
from datetime import date

from app.clients.ota import OtaReservation


class InMemoryOtaClient:
    # 데모용 모의 OTA, 요청 스레드 동시 접근 대비 Lock
    def __init__(self) -> None:
        self._reservations: dict[tuple[str, str], OtaReservation] = {}
        self._lock = threading.Lock()

    def put(self, channel: str, reservation: OtaReservation) -> None:
        with self._lock:
            self._reservations[(channel, reservation.external_id)] = reservation

    def clear(self) -> None:
        with self._lock:
            self._reservations.clear()

    def fetch_reservation(self, channel: str, external_id: str) -> OtaReservation | None:
        with self._lock:
            return self._reservations.get((channel, external_id))

    def list_reservations(self, channel: str, since: date) -> list[OtaReservation]:
        with self._lock:
            return [r for (ch, _), r in self._reservations.items() if ch == channel and r.check_out > since]


demo_ota_client = InMemoryOtaClient()
