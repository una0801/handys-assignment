from collections import Counter
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Iterable, Iterator


class RoomTypeNotFoundError(Exception):
    pass


@dataclass(frozen=True)
class ReservationRequest:
    room_type_id: int
    check_in: date
    check_out: date


@dataclass(frozen=True)
class OtaEvent:
    channel: str
    event_id: str
    external_id: str
    event_type: str


def is_valid_stay(check_in: date, check_out: date) -> bool:
    # reservations CHECK (check_in < check_out)와 같은 판정
    return check_in < check_out


def stay_dates(check_in: date, check_out: date) -> Iterator[date]:
    # 체크아웃 날은 숙박일 아님, 오름차순 고정으로 날짜 겹치는 트랜잭션 간 데드락 방지
    for i in range((check_out - check_in).days):
        yield check_in + timedelta(days=i)


def stay_date_deltas(released: Iterable[date], reserved: Iterable[date]) -> list[tuple[date, int]]:
    # 겹치는 날짜는 상쇄, 증감 0이 아닌 날짜만 오름차순 (ADR 0002 4단계)
    deltas = Counter(reserved)
    deltas.subtract(released)
    return sorted((stay_date, delta) for stay_date, delta in deltas.items() if delta)
