"""Перечисления предметной области (соответствуют ENUM-типам PostgreSQL)."""
import enum

from sqlalchemy import Enum as SAEnum

from app.database import SCHEMA


class ClassType(str, enum.Enum):
    """Класс обслуживания (class_type_enum)."""

    Economy = "Economy"
    Business = "Business"
    First = "First"


class BookingStatus(str, enum.Enum):
    """Статус бронирования (booking_status_enum)."""

    pending = "pending"        # ожидает оплаты
    confirmed = "confirmed"    # подтверждено (оплачено)
    cancelled = "cancelled"    # отменено / аннулировано


class PaymentMethod(str, enum.Enum):
    """Способ оплаты (payment_method_enum)."""

    card = "card"
    cash = "cash"
    sbp = "sbp"
    transfer = "transfer"


class PaymentStatus(str, enum.Enum):
    """Статус платежа (payment_status_enum)."""

    success = "success"
    failed = "failed"
    refunded = "refunded"


def pg_enum(py_enum: type, name: str) -> SAEnum:
    """Тип SQLAlchemy для уже существующего в БД ENUM-типа."""
    return SAEnum(
        py_enum,
        name=name,
        schema=SCHEMA,
        create_type=False,
        values_callable=lambda e: [m.value for m in e],
    )


#: Человекочитаемые названия статусов для интерфейса.
BOOKING_STATUS_TITLES = {
    BookingStatus.pending: "Ожидает оплаты",
    BookingStatus.confirmed: "Подтверждено",
    BookingStatus.cancelled: "Отменено",
}
