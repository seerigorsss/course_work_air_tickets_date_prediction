"""Схемы поиска рейсов, детальной информации о рейсе и схемы салона."""
import datetime as dt
from decimal import Decimal
from typing import List, Optional

from pydantic import BaseModel, ConfigDict

from app.models.enums import ClassType


class AirportBrief(BaseModel):
    """Краткие сведения об аэропорте."""

    model_config = ConfigDict(from_attributes=True)

    airport_id: int
    iata_code: str
    name: str
    city: str
    country: str
    timezone: str


class AirlineBrief(BaseModel):
    """Краткие сведения об авиакомпании."""

    model_config = ConfigDict(from_attributes=True)

    aircompany_id: int
    iata_code: str
    name: str


class AircraftBrief(BaseModel):
    """Тип воздушного судна."""

    model_config = ConfigDict(from_attributes=True)

    aircraft_id: int
    model: str
    manufacturer: str
    total_capacity: int
    seatmap: str


class FareOut(BaseModel):
    """Тарифный план с итоговой ценой (база + налог)."""

    ticket_rate_id: int
    rate_code: str
    class_type: ClassType
    base_price: Decimal
    tax_percent: Decimal
    total_price: Decimal
    currency: str
    #: Итоговая цена в рублях (для сравнения тарифов в разных валютах).
    total_price_rub: Decimal
    hand_baggage_kg: int
    baggage_allowance_kg: int
    refundable: bool
    exchangeable: bool


class SegmentOut(BaseModel):
    """Сегмент маршрута — один рейс."""

    flight_id: int
    flight_number: str
    airline: AirlineBrief
    aircraft: AircraftBrief
    origin: AirportBrief
    destination: AirportBrief
    #: Местные дата и время вылета/прилёта.
    departure: dt.datetime
    arrival: dt.datetime
    duration_minutes: int
    available_seats: int
    #: Тариф, выбранный для сегмента (самый дешёвый из подходящих под фильтры).
    fare: Optional[FareOut] = None


class ItineraryOut(BaseModel):
    """Вариант перелёта (прямой или с пересадками)."""

    segments: List[SegmentOut]
    stops: int
    departure: dt.datetime
    arrival: dt.datetime
    #: Общее время в пути, включая пересадки, минут.
    duration_minutes: int
    airlines: List[str]
    class_type: Optional[ClassType] = None
    has_baggage: bool
    refundable: bool
    price_per_passenger_rub: Decimal
    total_price_rub: Decimal


class SearchResponse(BaseModel):
    """Результат поиска рейсов."""

    origin: str
    destination: str
    date: dt.date
    passengers: int
    count: int
    items: List[ItineraryOut]
    #: Авиакомпании, встречающиеся в результатах (для фильтра).
    airlines: List[AirlineBrief]
    message: Optional[str] = None


class SeatOut(BaseModel):
    """Место в салоне."""

    number: str
    occupied: bool


class SeatRowOut(BaseModel):
    """Ряд кресел; ``None`` в списке обозначает проход."""

    row: int
    seats: List[Optional[SeatOut]]


class SeatMapOut(BaseModel):
    """Схема салона воздушного судна с занятыми местами."""

    flight_id: int
    layout: str
    letters: List[str]
    total: int
    occupied_count: int
    available: int
    rows: List[SeatRowOut]


class FlightDetailOut(BaseModel):
    """Детальная информация о рейсе (ТЗ п. 4.1.1.1)."""

    flight_id: int
    flight_number: str
    airline: AirlineBrief
    aircraft: AircraftBrief
    tail_number: str
    origin: AirportBrief
    destination: AirportBrief
    departure: dt.datetime
    arrival: dt.datetime
    duration_minutes: int
    available_seats: int
    booked_seats: int
    fares: List[FareOut]
    seatmap: SeatMapOut
