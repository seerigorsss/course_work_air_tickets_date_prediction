"""Схемы административной части: справочники, рейсы, парсер, копии, отчёты."""
import datetime as dt
from decimal import Decimal
from typing import Generic, List, Optional, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.enums import ClassType
from app.schemas import validators as v
from app.utils.timeutil import is_valid_timezone

T = TypeVar("T")


class Page(BaseModel, Generic[T]):
    """Страница списка с общим количеством записей."""

    total: int
    items: List[T]


# --- Авиакомпании ------------------------------------------------------------
class AirCompanyIn(BaseModel):
    iata_code: str
    name: str = Field(min_length=1, max_length=255)
    country: str = Field(min_length=1, max_length=100)
    founding_date: Optional[dt.date] = None
    website: Optional[str] = Field(default=None, max_length=255)
    phone: Optional[str] = None

    _iata = field_validator("iata_code")(classmethod(lambda cls, x: v.airline_iata(x)))
    _phone = field_validator("phone")(classmethod(lambda cls, x: v.phone(x)))

    @field_validator("founding_date")
    @classmethod
    def _date(cls, value: Optional[dt.date]) -> Optional[dt.date]:
        if value and value > dt.date.today():
            raise ValueError("дата основания не может быть в будущем")
        return value


class AirCompanyOut(AirCompanyIn):
    model_config = ConfigDict(from_attributes=True)
    aircompany_id: int


# --- Аэропорты ---------------------------------------------------------------
class AirportIn(BaseModel):
    iata_code: str
    name: str = Field(min_length=1, max_length=255)
    country: str = Field(min_length=1, max_length=100)
    city: str = Field(min_length=1, max_length=100)
    latitude: Decimal = Field(ge=-90, le=90)
    longitude: Decimal = Field(ge=-180, le=180)
    timezone: str = Field(min_length=1, max_length=50)
    terminal_count: int = Field(ge=1, le=20)
    runway_count: int = Field(ge=1, le=20)

    _iata = field_validator("iata_code")(classmethod(lambda cls, x: v.airport_iata(x)))

    @field_validator("timezone")
    @classmethod
    def _tz(cls, value: str) -> str:
        if not is_valid_timezone(value):
            raise ValueError("неизвестный часовой пояс; пример: Europe/Moscow")
        return value


class AirportOut(AirportIn):
    model_config = ConfigDict(from_attributes=True)
    airport_id: int


# --- Воздушные суда ----------------------------------------------------------
class AircraftIn(BaseModel):
    tail_number: str = Field(min_length=2, max_length=20)
    model: str = Field(min_length=1, max_length=100)
    manufacturer: str = Field(min_length=1, max_length=100)
    total_capacity: int = Field(ge=1, le=900)
    seatmap: str
    aircompany_id: int

    _seatmap = field_validator("seatmap")(classmethod(lambda cls, x: v.seatmap(x)))

    @field_validator("tail_number")
    @classmethod
    def _tail(cls, value: str) -> str:
        return value.strip().upper()


class AircraftOut(AircraftIn):
    model_config = ConfigDict(from_attributes=True)
    aircraft_id: int


# --- Тарифные планы ----------------------------------------------------------
class TicketRateIn(BaseModel):
    aircompany_id: int
    rate_code: str = Field(min_length=1, max_length=10)
    class_type: ClassType
    base_price: Decimal = Field(ge=0, le=Decimal("9999999999"))
    currency: str = "RUB"
    tax_percent: Decimal = Field(default=Decimal(0), ge=0, le=100)
    hand_baggage_kg: int = Field(ge=0, le=50)
    baggage_allowance_kg: int = Field(ge=0, le=100)
    refundable: bool = False
    exchangeable: bool = False

    _currency = field_validator("currency")(classmethod(lambda cls, x: v.currency_code(x)))

    @field_validator("rate_code")
    @classmethod
    def _code(cls, value: str) -> str:
        return value.strip().upper()


class TicketRateOut(TicketRateIn):
    model_config = ConfigDict(from_attributes=True)
    ticket_rate_id: int


# --- Рейсы -------------------------------------------------------------------
class FlightIn(BaseModel):
    """Рейс; время указывается местное для аэропортов вылета и прилёта."""

    flight_number: str
    departure_date: dt.date
    departure_time: dt.time
    arrival_date: dt.date
    arrival_time: dt.time
    source_airport_id: int
    dest_airport_id: int
    aircraft_id: int

    _number = field_validator("flight_number")(classmethod(lambda cls, x: v.flight_number(x)))

    @model_validator(mode="after")
    def _airports(self) -> "FlightIn":
        if self.source_airport_id == self.dest_airport_id:
            raise ValueError("аэропорты вылета и назначения должны различаться")
        return self


class FlightAdminOut(BaseModel):
    flight_id: int
    flight_number: str
    departure_date: dt.date
    departure_time: dt.time
    arrival_date: dt.date
    arrival_time: dt.time
    source_airport_id: int
    dest_airport_id: int
    aircraft_id: int
    origin: str
    destination: str
    airline: str
    aircraft_model: str
    tail_number: str
    capacity: int
    available_seats: int
    booked_seats: int
    duration_minutes: int


# --- Парсер ------------------------------------------------------------------
class ParserSettingsIn(BaseModel):
    """Параметры парсера: источники, периодичность, глубина сбора (ТЗ п. 4.1.2.2)."""

    interval_minutes: int = Field(ge=1, le=10080)
    depth_days: int = Field(ge=1, le=365)
    step_days: int = Field(ge=1, le=30)
    sources: List[str] = Field(min_length=1)
    routes: List[List[str]] = Field(min_length=1, max_length=100)
    enabled: Optional[bool] = None

    @field_validator("routes")
    @classmethod
    def _routes(cls, value: List[List[str]]) -> List[List[str]]:
        result = []
        for pair in value:
            if len(pair) != 2:
                raise ValueError("маршрут задаётся парой IATA-кодов [откуда, куда]")
            a, b = v.airport_iata(pair[0]), v.airport_iata(pair[1])
            if a == b:
                raise ValueError(f"маршрут {a}-{b}: аэропорты совпадают")
            if [a, b] not in result:
                result.append([a, b])
        return result


class ParserRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    run_id: int
    started_at: dt.datetime
    finished_at: Optional[dt.datetime] = None
    status: str
    trigger_type: str
    routes_total: int
    routes_done: int
    records_saved: int
    errors_count: int
    resumed_from: Optional[int] = None


class ParserStatusOut(BaseModel):
    enabled: bool
    running: bool
    interval_minutes: int
    depth_days: int
    step_days: int
    sources: List[str]
    available_sources: List[str]
    routes: List[List[str]]
    current_run: Optional[ParserRunOut] = None
    last_run: Optional[ParserRunOut] = None
    next_run_at: Optional[dt.datetime] = None
    observations_total: int


class ParserLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    log_id: int
    run_id: Optional[int] = None
    created_at: dt.datetime
    level: str
    source: Optional[str] = None
    route: Optional[str] = None
    http_status: Optional[int] = None
    message: str


# --- Резервные копии ---------------------------------------------------------
class BackupOut(BaseModel):
    name: str
    size_bytes: int
    created_at: dt.datetime
    automatic: bool


class MessageOut(BaseModel):
    message: str
