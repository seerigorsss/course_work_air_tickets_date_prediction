"""ORM-модели служебных таблиц: администраторы, наблюдения цен, парсер."""
import datetime as dt
from decimal import Decimal
from typing import Optional

from sqlalchemy import BigInteger, Boolean, Date, DateTime, ForeignKey, Integer, Numeric, SmallInteger, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.enums import ClassType, pg_enum


class AdminUser(Base):
    """Администратор системы."""

    __tablename__ = "admin_user"

    admin_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    login: Mapped[str] = mapped_column(String(50), unique=True)
    full_name: Mapped[str] = mapped_column(String(200))
    password_hash: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PriceObservation(Base):
    """Наблюдение цены билета, собранное парсером из внешнего источника."""

    __tablename__ = "price_observation"

    observation_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    source: Mapped[str] = mapped_column(String(30))
    source_airport_id: Mapped[int] = mapped_column(ForeignKey("airport.airport_id"))
    dest_airport_id: Mapped[int] = mapped_column(ForeignKey("airport.airport_id"))
    carrier_code: Mapped[str] = mapped_column(String(3), default="")
    #: Номер рейса (пустая строка, если источник его не сообщил).
    flight_number: Mapped[str] = mapped_column(String(10), default="")
    class_type: Mapped[ClassType] = mapped_column(pg_enum(ClassType, "class_type_enum"), default=ClassType.Economy)
    departure_date: Mapped[dt.date] = mapped_column(Date)
    observed_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    observed_on: Mapped[dt.date] = mapped_column(Date, server_default=func.current_date())
    days_before: Mapped[int] = mapped_column(SmallInteger)
    price: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(3), default="RUB")


class ParserSettings(Base):
    """Настройки парсера (единственная запись с id = 1)."""

    __tablename__ = "parser_settings"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, default=1)
    #: Включён ли запуск по расписанию.
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    #: Периодичность запуска, минут.
    interval_minutes: Mapped[int] = mapped_column(Integer, default=360)
    #: Глубина сбора: на сколько дней вперёд запрашиваются цены.
    depth_days: Mapped[int] = mapped_column(Integer, default=90)
    #: Шаг перебора дат вылета, дней.
    step_days: Mapped[int] = mapped_column(Integer, default=3)
    #: Включённые источники: список имён (``demo``, ``travelpayouts``).
    sources: Mapped[list] = mapped_column(JSONB, default=list)
    #: Отслеживаемые маршруты: список пар ``["SVO", "LED"]``.
    routes: Mapped[list] = mapped_column(JSONB, default=list)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ParserRun(Base):
    """Один запуск процесса сбора цен."""

    __tablename__ = "parser_run"

    run_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    started_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(20), default="running")
    trigger_type: Mapped[str] = mapped_column(String(20), default="manual")
    routes_total: Mapped[int] = mapped_column(Integer, default=0)
    #: Курсор: сколько маршрутов уже обработано (для возобновления).
    routes_done: Mapped[int] = mapped_column(Integer, default=0)
    records_saved: Mapped[int] = mapped_column(Integer, default=0)
    errors_count: Mapped[int] = mapped_column(Integer, default=0)
    resumed_from: Mapped[Optional[int]] = mapped_column(ForeignKey("parser_run.run_id"))


class ParserLog(Base):
    """Запись журнала работы парсера."""

    __tablename__ = "parser_log"

    log_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    run_id: Mapped[Optional[int]] = mapped_column(ForeignKey("parser_run.run_id"))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    level: Mapped[str] = mapped_column(String(10))
    source: Mapped[Optional[str]] = mapped_column(String(30))
    route: Mapped[Optional[str]] = mapped_column(String(20))
    http_status: Mapped[Optional[int]] = mapped_column(SmallInteger)
    message: Mapped[str] = mapped_column(Text)
