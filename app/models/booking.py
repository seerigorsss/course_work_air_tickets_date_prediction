"""ORM-модели покупателей, пассажиров, бронирований, билетов и оплат."""
import datetime as dt
from decimal import Decimal
from typing import List, Optional

from sqlalchemy import BigInteger, Date, DateTime, FetchedValue, ForeignKey, Numeric, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.enums import BookingStatus, PaymentMethod, PaymentStatus, pg_enum
from app.models.flight import Flight
from app.models.reference import TicketRate


class Buyer(Base):
    """Покупатель — зарегистрированный пользователь, оформляющий и оплачивающий заказы."""

    __tablename__ = "buyer"

    buyer_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True)
    first_name: Mapped[str] = mapped_column(String(100))
    last_name: Mapped[str] = mapped_column(String(100))
    date_of_birth: Mapped[dt.date] = mapped_column(Date)
    nationality: Mapped[str] = mapped_column(String(2))
    phone: Mapped[Optional[str]] = mapped_column(String(20))
    password_hash: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    bookings: Mapped[List["BookingRoute"]] = relationship(back_populates="buyer", passive_deletes="all")


class Passenger(Base):
    """Пассажир — субъект перевозки; данные паспорта вносятся в билет."""

    __tablename__ = "passenger"

    passenger_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    passport_number: Mapped[str] = mapped_column(String(20), unique=True)
    first_name: Mapped[str] = mapped_column(String(100))
    last_name: Mapped[str] = mapped_column(String(100))
    date_of_birth: Mapped[dt.date] = mapped_column(Date)
    nationality: Mapped[str] = mapped_column(String(2))
    phone: Mapped[Optional[str]] = mapped_column(String(20))
    email: Mapped[Optional[str]] = mapped_column(String(255))


class BookingRoute(Base):
    """Маршрут бронирования (заказ): объединяет билеты одного или нескольких пассажиров."""

    __tablename__ = "booking_route"

    booking_route_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    #: PNR-код бронирования.
    booking_code: Mapped[str] = mapped_column(String(20), unique=True)
    route_code: Mapped[str] = mapped_column(String(20))
    booking_status: Mapped[BookingStatus] = mapped_column(
        pg_enum(BookingStatus, "booking_status_enum"), default=BookingStatus.pending
    )
    booking_datetime: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    #: Крайний срок оплаты.
    expiration_datetime: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True))
    buyer_id: Mapped[int] = mapped_column(ForeignKey("buyer.buyer_id"))

    buyer: Mapped[Buyer] = relationship(back_populates="bookings")
    tickets: Mapped[List["Ticket"]] = relationship(back_populates="booking", order_by="Ticket.ticket_id",
                                                  passive_deletes="all")
    payment: Mapped[Optional["Payment"]] = relationship(back_populates="booking", uselist=False,
                                                         passive_deletes=True)


class Ticket(Base):
    """
    Электронный билет: право пассажира на перелёт конкретным рейсом
    на конкретном месте. Итоговая стоимость вычисляется триггером БД.
    """

    __tablename__ = "ticket"
    # После INSERT ORM получает вычисленную триггером стоимость через RETURNING.
    __mapper_args__ = {"eager_defaults": True}

    ticket_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    ticket_number: Mapped[str] = mapped_column(String(30), unique=True)
    #: Дата оформления (столбец ``date``).
    issue_date: Mapped[dt.date] = mapped_column("date", Date, server_default=func.current_date())
    seat_number: Mapped[str] = mapped_column(String(5))
    total_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), server_default=FetchedValue())
    passenger_id: Mapped[int] = mapped_column(ForeignKey("passenger.passenger_id"))
    flight_id: Mapped[int] = mapped_column(ForeignKey("flight.flight_id"))
    booking_route_id: Mapped[int] = mapped_column(ForeignKey("booking_route.booking_route_id"))
    ticket_rate_id: Mapped[int] = mapped_column(ForeignKey("ticket_rate.ticket_rate_id"))

    passenger: Mapped[Passenger] = relationship()
    flight: Mapped[Flight] = relationship(back_populates="tickets")
    booking: Mapped[BookingRoute] = relationship(back_populates="tickets")
    rate: Mapped[TicketRate] = relationship()


class Payment(Base):
    """Оплата бронирования (не более одной записи на бронирование)."""

    __tablename__ = "payment"

    payment_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    payment_number: Mapped[str] = mapped_column(String(50), unique=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(3), default="RUB")
    method: Mapped[PaymentMethod] = mapped_column(pg_enum(PaymentMethod, "payment_method_enum"))
    payment_status: Mapped[PaymentStatus] = mapped_column(pg_enum(PaymentStatus, "payment_status_enum"))
    payment_datetime: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    booking_route_id: Mapped[int] = mapped_column(ForeignKey("booking_route.booking_route_id"), unique=True)

    booking: Mapped[BookingRoute] = relationship(back_populates="payment")
