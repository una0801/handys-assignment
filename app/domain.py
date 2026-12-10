from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class ReservationRequest:
    room_type_id: int
    check_in: date
    check_out: date
