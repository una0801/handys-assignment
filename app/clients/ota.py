from dataclasses import dataclass
from datetime import date
from typing import Protocol


@dataclass(frozen=True)
class OtaReservation:
    external_id: str
    status: str  # "confirmed" | "cancelled"
    room_type_id: int
    check_in: date
    check_out: date


class OtaLookupError(Exception):
    pass


class OtaClient(Protocol):
    def fetch_reservation(self, channel: str, external_id: str) -> OtaReservation | None:
        """None이면 OTA에 예약 없음 (404), timeout 등은 OtaLookupError"""
        ...

    def list_reservations(self, channel: str, since: date) -> list[OtaReservation]:
        """check_out > since인 예약 목록, 실패는 OtaLookupError"""
        ...


def get_ota_client() -> OtaClient:
    # 실제 OTA HTTP 연동은 과제 범위 밖, 테스트에서 가짜로 교체
    raise NotImplementedError("OTA client is not configured")
