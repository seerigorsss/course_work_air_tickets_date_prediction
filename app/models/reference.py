"""
ORM-модели справочников: авиакомпании, аэропорты, воздушные суда,
тарифные планы и курсы валют.
"""
import datetime as dt
from decimal import Decimal
from typing import List, Optional

from sqlalchemy import BigInteger, Boolean, Date, ForeignKey, Numeric, SmallInteger, String, DateTime, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.enums import ClassType, pg_enum


class AirCompany(Base):
    """Авиакомпания-перевозчик; идентифицируется двухбуквенным IATA-кодом."""

    __tablename__ = "aircompany"

    aircompany_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    iata_code: Mapped[str] = mapped_column(String(2), unique=True)
    name: Mapped[str] = mapped_column(String(255))
    country: Mapped[str] = mapped_column(String(100))
    founding_date: Mapped[Optional[dt.date]] = mapped_column(Date)
    website: Mapped[Optional[str]] = mapped_column(String(255))
    phone: Mapped[Optional[str]] = mapped_column(String(20))

    aircraft: Mapped[List["Aircraft"]] = relationship(back_populates="aircompany", passive_deletes="all")
    rates: Mapped[List["TicketRate"]] = relationship(back_populates="aircompany", passive_deletes="all")


class Airport(Base):
    """Аэропорт; идентифицируется трёхбуквенным IATA-кодом."""

    __tablename__ = "airport"

    airport_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    iata_code: Mapped[str] = mapped_column(String(3), unique=True)
    name: Mapped[str] = mapped_column(String(255))
    country: Mapped[str] = mapped_column(String(100))
    city: Mapped[str] = mapped_column(String(100))
    latitude: Mapped[Decimal] = mapped_column(Numeric(9, 6))
    longitude: Mapped[Decimal] = mapped_column(Numeric(9, 6))
    #: Часовой пояс IANA, например ``Europe/Moscow``.
    timezone: Mapped[str] = mapped_column(String(50))
    terminal_count: Mapped[int] = mapped_column(SmallInteger)
    runway_count: Mapped[int] = mapped_column(SmallInteger)


class Aircraft(Base):
    """Воздушное судно, принадлежащее ровно одной авиакомпании."""

    __tablename__ = "aircraft"

    aircraft_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    tail_number: Mapped[str] = mapped_column(String(20), unique=True)
    model: Mapped[str] = mapped_column(String(100))
    manufacturer: Mapped[str] = mapped_column(String(100))
    total_capacity: Mapped[int] = mapped_column(SmallInteger)
    #: Схема рассадки в ряду, например ``3-3`` или ``2-4-2``.
    seatmap: Mapped[str] = mapped_column(String(20))
    aircompany_id: Mapped[int] = mapped_column(ForeignKey("aircompany.aircompany_id"))

    aircompany: Mapped[AirCompany] = relationship(back_populates="aircraft")


class TicketRate(Base):
    """Тарифный план авиакомпании (класс, цена, багаж, условия возврата/обмена)."""

    __tablename__ = "ticket_rate"

    ticket_rate_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    aircompany_id: Mapped[int] = mapped_column(ForeignKey("aircompany.aircompany_id"))
    rate_code: Mapped[str] = mapped_column(String(10))
    class_type: Mapped[ClassType] = mapped_column(pg_enum(ClassType, "class_type_enum"))
    base_price: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(3), default="RUB")
    tax_percent: Mapped[Decimal] = mapped_column(Numeric(5, 2), default=0)
    hand_baggage_kg: Mapped[int] = mapped_column(SmallInteger)
    baggage_allowance_kg: Mapped[int] = mapped_column(SmallInteger)
    refundable: Mapped[bool] = mapped_column(Boolean, default=False)
    exchangeable: Mapped[bool] = mapped_column(Boolean, default=False)

    aircompany: Mapped[AirCompany] = relationship(back_populates="rates")

    @property
    def total_price(self) -> Decimal:
        """Итоговая стоимость с учётом налога (та же формула, что в триггере БД)."""
        value = self.base_price * (1 + self.tax_percent / Decimal(100))
        return value.quantize(Decimal("0.01"))


class CurrencyRate(Base):
    """Курс валюты к рублю."""

    __tablename__ = "currency_rate"

    currency: Mapped[str] = mapped_column(String(3), primary_key=True)
    rate_to_rub: Mapped[Decimal] = mapped_column(Numeric(12, 4))
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
