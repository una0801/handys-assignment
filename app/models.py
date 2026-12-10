from datetime import date, datetime
from enum import Enum

from sqlalchemy import (
    JSON,
    CheckConstraint,
    Computed,
    Date,
    DateTime,
    ForeignKey,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

APP_CHANNEL = "app"


class ReservationStatus(str, Enum):
    PENDING = "pending"
    CONFIRMED = "confirmed"
    OVERBOOKED = "overbooked"
    CANCELLED = "cancelled"


# 재고를 차지하고 있는 상태
HOLDING_STATUSES = (ReservationStatus.CONFIRMED.value, ReservationStatus.OVERBOOKED.value)


class OpsTaskType(str, Enum):
    OVERBOOKING = "overbooking"
    RECONCILE_MISMATCH = "reconcile_mismatch"


class OpsTaskStatus(str, Enum):
    OPEN = "open"
    DONE = "done"


def check_values_in(column: str, enum: type[Enum]) -> CheckConstraint:
    # 상태값 목록은 Enum 한 곳에서만 정의
    values = ", ".join(f"'{member.value}'" for member in enum)
    return CheckConstraint(f"{column} IN ({values})")


class Base(DeclarativeBase):
    pass


class RoomType(Base):
    __tablename__ = "room_types"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(100))


class Inventory(Base):
    __tablename__ = "inventory"
    # sold <= total 없음 (ADR 0003)
    __table_args__ = (
        CheckConstraint("sold >= 0"),
        CheckConstraint("total >= 0"),
    )

    room_type_id: Mapped[int] = mapped_column(ForeignKey("room_types.id"), primary_key=True)
    stay_date: Mapped[date] = mapped_column(Date, primary_key=True)
    total: Mapped[int]
    sold: Mapped[int]


class Reservation(Base):
    __tablename__ = "reservations"
    __table_args__ = (
        UniqueConstraint("channel", "external_id"),
        CheckConstraint("check_in < check_out"),
        CheckConstraint(f"(channel = '{APP_CHANNEL}') = (external_id IS NULL)"),
        # pending은 OTA 조회 전이라 객실·날짜 모름 (ADR 0002 1단계)
        CheckConstraint(
            f"status = '{ReservationStatus.PENDING.value}' OR "
            "(room_type_id IS NOT NULL AND check_in IS NOT NULL AND check_out IS NOT NULL)"
        ),
        check_values_in("status", ReservationStatus),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    room_type_id: Mapped[int | None] = mapped_column(ForeignKey("room_types.id"))
    channel: Mapped[str] = mapped_column(String(32))
    external_id: Mapped[str | None] = mapped_column(String(64, collation="utf8mb4_0900_bin"))
    check_in: Mapped[date | None] = mapped_column(Date)
    check_out: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(20))


class ChannelEvent(Base):
    __tablename__ = "channel_events"
    __table_args__ = (UniqueConstraint("channel", "event_id"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    channel: Mapped[str] = mapped_column(String(32))
    event_id: Mapped[str] = mapped_column(String(64, collation="utf8mb4_0900_bin"))
    external_id: Mapped[str] = mapped_column(String(64, collation="utf8mb4_0900_bin"))
    event_type: Mapped[str] = mapped_column(String(32))
    received_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=text("CURRENT_TIMESTAMP")
    )


class OpsTask(Base):
    __tablename__ = "ops_tasks"
    __table_args__ = (
        check_values_in("type", OpsTaskType),
        check_values_in("status", OpsTaskStatus),
        # 처리 중 작업은 예약·종류당 1건, 끝난 작업은 NULL이라 여러 건
        UniqueConstraint("type", "open_reservation_id", name="uq_ops_tasks_open"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    type: Mapped[str] = mapped_column(String(32))
    reservation_id: Mapped[int] = mapped_column(ForeignKey("reservations.id"))
    detail: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(20))
    open_reservation_id: Mapped[int | None] = mapped_column(
        Computed(f"IF(status = '{OpsTaskStatus.OPEN.value}', reservation_id, NULL)", persisted=False)
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=text("CURRENT_TIMESTAMP")
    )
