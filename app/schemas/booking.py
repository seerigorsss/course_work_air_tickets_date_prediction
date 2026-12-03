"""Схемы бронирования, электронных билетов и оплаты."""
import datetime as dt
from decimal import Decimal
from typing import List, Optional

from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator

from app.models.enums import BookingStatus, ClassType, PaymentMethod, PaymentStatus
from app.schemas import validators as v


class PassengerIn(BaseModel):
    """Паспортные данные пассажира."""

    passport_number: str = Field(min_length=5, max_length=25)
    first_name: str = Field(min_length=1, max_length=100)
    last_name: str = Field(min_length=1, max_length=100)
    date_of_birth: dt.date
    nationality: str = "RU"
    phone: Optional[str] = None
    email: Optional[EmailStr] = None

    _names = field_validator("first_name", "last_name")(classmethod(lambda cls, x: v.person_name(x)))
    _nat = field_validator("nationality")(classmethod(lambda cls, x: v.nationality(x)))
    _phone = field_validator("phone")(classmethod(lambda cls, x: v.phone(x)))
    _dob = field_validator("date_of_birth")(classmethod(lambda cls, x: v.birth_date(x)))

    @model_validator(mode="after")
    def _passport(self) -> "PassengerIn":
        # формат номера паспорта зависит от гражданства
        self.passport_number = v.passport_number(self.passport_number, self.nationality)
        return self


class SegmentIn(BaseModel):
    """Выбор для одного сегмента: рейс, тариф и места пассажиров (по порядку)."""

    flight_id: int
    ticket_rate_id: int
    seats: List[str] = Field(min_length=1, max_length=9)

    @field_validator("seats")
    @classmethod
    def _seats(cls, value: List[str]) -> List[str]:
        seats = [v.seat_number(s) for s in value]
        if len(set(seats)) != len(seats):
            raise ValueError("одно место выбрано для нескольких пассажиров")
        return seats


class BookingCreate(BaseModel):
    """Запрос на создание бронирования."""

    segments: List[SegmentIn] = Field(min_length=1, max_length=4)
    passengers: List[PassengerIn] = Field(min_length=1, max_length=9)

    @model_validator(mode="after")
    def _consistency(self) -> "BookingCreate":
        for segment in self.segments:
            if len(segment.seats) != len(self.passengers):
                raise ValueError("для каждого пассажира необходимо выбрать место на каждом рейсе")
        passports = [p.passport_number for p in self.passengers]
        if len(set(passports)) != len(passports):
            raise ValueError("паспортные данные пассажиров повторяются")
        flights = [s.flight_id for s in self.segments]
        if len(set(flights)) != len(flights):
            raise ValueError("рейс указан несколько раз")
        return self


class TicketOut(BaseModel):
    """Электронный билет."""

    ticket_number: str
    issue_date: dt.date
    seat_number: str
    total_price: Decimal
    currency: str
    passenger_name: str
    passport_number: str
    flight_id: int
    flight_number: str
    airline: str
    airline_code: str
    origin: str
    origin_city: str
    destination: str
    destination_city: str
    departure: dt.datetime
    arrival: dt.datetime
    rate_code: str
    class_type: ClassType
    hand_baggage_kg: int
    baggage_allowance_kg: int
    refundable: bool
    exchangeable: bool


class PaymentOut(BaseModel):
    """Сведения об оплате."""

    payment_number: str
    amount: Decimal
    currency: str
    method: PaymentMethod
    payment_status: PaymentStatus
    payment_datetime: dt.datetime


class BookingOut(BaseModel):
    """Бронирование с билетами и оплатой."""

    booking_code: str
    route_code: str
    status: BookingStatus
    status_title: str
    booking_datetime: dt.datetime
    expiration_datetime: dt.datetime
    #: Сколько секунд осталось до аннулирования (для ожидающих оплаты).
    seconds_to_expire: Optional[int] = None
    route: str
    total_amount_rub: Decimal
    tickets: List[TicketOut]
    payment: Optional[PaymentOut] = None
    can_pay: bool
    can_cancel: bool
    message: Optional[str] = None


class BookingSummary(BaseModel):
    """Строка истории бронирований."""

    booking_code: str
    status: BookingStatus
    status_title: str
    booking_datetime: dt.datetime
    expiration_datetime: dt.datetime
    route: str
    first_departure: Optional[dt.datetime] = None
    passengers: int
    tickets: int
    total_amount_rub: Decimal
    payment_status: Optional[PaymentStatus] = None


class PaymentRequest(BaseModel):
    """
    Запрос на оплату бронирования. Реквизиты зависят от способа оплаты:
    карта — номер, срок, CVC; СБП — телефон; перевод — номер счёта.
    Реквизиты не сохраняются в БД.
    """

    method: PaymentMethod
    card_number: Optional[str] = None
    card_holder: Optional[str] = None
    card_expiry: Optional[str] = Field(default=None, description="ММ/ГГ")
    card_cvc: Optional[str] = None
    phone: Optional[str] = None
    account_number: Optional[str] = None

    @model_validator(mode="after")
    def _requisites(self) -> "PaymentRequest":
        if self.method == PaymentMethod.cash:
            raise ValueError("оплата наличными недоступна в веб-интерфейсе")
        if self.method == PaymentMethod.card:
            digits = "".join(ch for ch in (self.card_number or "") if ch.isdigit())
            if not 13 <= len(digits) <= 19 or not _luhn_ok(digits):
                raise ValueError("неверный номер банковской карты")
            self.card_number = digits
            if not self.card_expiry or not _expiry_ok(self.card_expiry):
                raise ValueError("неверный или истёкший срок действия карты (ММ/ГГ)")
            if not self.card_cvc or not self.card_cvc.isdigit() or len(self.card_cvc) not in (3, 4):
                raise ValueError("CVC — 3 или 4 цифры")
        elif self.method == PaymentMethod.sbp:
            self.phone = v.phone(self.phone)
            if not self.phone:
                raise ValueError("для оплаты через СБП укажите номер телефона")
        elif self.method == PaymentMethod.transfer:
            digits = "".join(ch for ch in (self.account_number or "") if ch.isdigit())
            if len(digits) != 20:
                raise ValueError("номер счёта — 20 цифр")
            self.account_number = digits
        return self


def _luhn_ok(digits: str) -> bool:
    """Проверка номера карты по алгоритму Луна."""
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def _expiry_ok(value: str) -> bool:
    """Срок действия карты ММ/ГГ не истёк."""
    try:
        month_s, year_s = value.strip().split("/")
        month, year = int(month_s), 2000 + int(year_s)
    except ValueError:
        return False
    if not 1 <= month <= 12:
        return False
    today = dt.date.today()
    return (year, month) >= (today.year, today.month)


class BookingCancelOut(BaseModel):
    """Результат отмены бронирования."""

    booking_code: str
    status: BookingStatus
    refunded: bool
    message: str
