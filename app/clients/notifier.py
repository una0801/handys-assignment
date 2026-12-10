import logging
from typing import Protocol

logger = logging.getLogger(__name__)


class Notifier(Protocol):
    def notify_overbooking(self, reservation_id: int, shortages: list[dict]) -> None:
        """shortages: [{"stay_date": "YYYY-MM-DD", "short": n}]"""
        ...


class LogNotifier:
    # 과제에서는 로그, 운영에서는 Slack 구현으로 교체 (ADR 0003)
    def notify_overbooking(self, reservation_id: int, shortages: list[dict]) -> None:
        logger.warning("overbooking reservation_id=%s shortages=%s", reservation_id, shortages)


def get_notifier() -> Notifier:
    return LogNotifier()
