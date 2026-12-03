"""
Бронирование, оформление электронных билетов, отмена и аннулирование.

Целостность данных (ТЗ п. 4.2.3) обеспечивается на двух уровнях:
  * приложение блокирует строки рейсов (SELECT ... FOR UPDATE) на время
    транзакции и проверяет наличие мест и занятость конкретных кресел;
  * БД гарантирует уникальность пары (рейс, место) и не допускает продажу
    сверх вместимости ВС (триггер trg_ticket_seats).
"""
import datetime as dt
from decimal import Decimal
from typing import Dict, List, Optional, Sequence

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload

from app.config import get_settings
from app.errors import ConflictError, NoSeatsError, NotFoundError, ValidationFailed
from app.models import (
    Aircraft, BookingRoute, BookingStatus, Buyer, Flight, Passenger, PaymentStatus, Ticket, TicketRate,
)
from app.models.enums import BOOKING_STATUS_TITLES
from app.schemas.booking import BookingCreate, BookingOut, BookingSummary, PassengerIn, PaymentOut, TicketOut
from app.services.crud import pg_error_info
from app.services.common import generate_pnr, generate_route_code, load_currency_rates, next_ticket_number, to_rub
from app.services.search_service import load_flights
from app.services.seatmap import is_valid_seat
from app.utils.timeutil import utcnow

#: Код ошибки триггера trg_ticket_seats «Нет свободных мест» (sql/03_triggers.sql).
NO_SEATS_SQLSTATE = "AT001"


# -----------------------------------------------------------------------------
#  Создание бронирования
# -----------------------------------------------------------------------------
async def _upsert_passenger(session: AsyncSession, data: PassengerIn) -> Passenger:
    """
    Находит пассажира по номеру паспорта (уникален в системе) или создаёт нового.
    Если паспорт уже зарегистрирован на другого человека — ошибка ввода.
    """
    passenger = await session.scalar(select(Passenger).where(Passenger.passport_number == data.passport_number))
    if passenger is None:
        passenger = Passenger(
            passport_number=data.passport_number,
            first_name=data.first_name,
            last_name=data.last_name,
            date_of_birth=data.date_of_birth,
            nationality=data.nationality,
            phone=data.phone,
            email=data.email,
        )
        session.add(passenger)
        await session.flush()
        return passenger

    same_person = (
        passenger.last_name.casefold() == data.last_name.casefold()
        and passenger.first_name.casefold() == data.first_name.casefold()
        and passenger.date_of_birth == data.date_of_birth
    )
    if not same_person:
        raise ConflictError(
            f"Паспорт {data.passport_number} уже зарегистрирован на другого пассажира. Проверьте паспортные данные",
            code="passport_mismatch",
        )
    # обновляем контактные данные, если они указаны
    if data.phone:
        passenger.phone = data.phone
    if data.email:
        passenger.email = data.email
    return passenger


async def create_booking(session: AsyncSession, buyer: Buyer, data: BookingCreate) -> str:
    """
    Создаёт бронирование: маршрут с PNR-кодом и электронные билеты для
    каждого пассажира на каждом сегменте. Возвращает PNR-код.
    """
    settings = get_settings()
    now = utcnow()
    pax = len(data.passengers)
    flight_ids = [s.flight_id for s in data.segments]

    # 1. Блокируем строки рейсов (в порядке id — во избежание взаимоблокировок)
    locked = (await session.scalars(
        select(Flight.flight_id).where(Flight.flight_id.in_(flight_ids)).order_by(Flight.flight_id).with_for_update()
    )).all()
    if len(locked) != len(set(flight_ids)):
        raise NotFoundError("Рейс не найден")
    flights = await load_flights(session, flight_ids)
    for f in flights.values():
        await session.refresh(f, ["available_seats", "booked_seats"])

    # 2. Проверяем каждый сегмент
    rates: Dict[int, TicketRate] = {}
    for seg in data.segments:
        flight = flights[seg.flight_id]
        if flight.departure_utc <= now:
            raise ValidationFailed(f"Рейс {flight.flight_number} уже вылетел — бронирование невозможно")
        rate = await session.get(TicketRate, seg.ticket_rate_id)
        if rate is None or rate.aircompany_id != flight.aircraft.aircompany_id:
            raise ValidationFailed(f"Тариф не относится к авиакомпании рейса {flight.flight_number}")
        rates[seg.flight_id] = rate
        if flight.available_seats < pax:
            raise NoSeatsError("Мест нет" if flight.available_seats == 0
                               else f"Мест нет: на рейсе {flight.flight_number} осталось "
                                    f"{flight.available_seats} свободных мест")
        for seat in seg.seats:
            if not is_valid_seat(seat, flight.aircraft.seatmap, flight.aircraft.total_capacity):
                raise ValidationFailed(f"Места {seat} нет в салоне рейса {flight.flight_number}")
        taken = (await session.scalars(
            select(Ticket.seat_number).where(Ticket.flight_id == flight.flight_id, Ticket.seat_number.in_(seg.seats))
        )).all()
        if taken:
            raise ConflictError(
                f"Место {', '.join(sorted(taken))} на рейсе {flight.flight_number} уже занято. Выберите другое",
                code="seat_taken",
            )

    # 3. Проверяем стыковку сегментов маршрута
    ordered = [flights[s.flight_id] for s in data.segments]
    for prev, nxt in zip(ordered, ordered[1:]):
        if prev.dest_airport_id != nxt.source_airport_id:
            raise ValidationFailed("Сегменты маршрута не стыкуются по аэропортам")
        gap = (nxt.departure_utc - prev.arrival_utc).total_seconds() / 60
        if gap < settings.min_connection_minutes:
            raise ValidationFailed("Недостаточное время для пересадки между рейсами")

    # 4. Пассажиры
    passengers = [await _upsert_passenger(session, p) for p in data.passengers]

    # 5. Маршрут бронирования с уникальным PNR-кодом
    pnr = generate_pnr()
    for _ in range(10):
        if not await session.scalar(select(func.count()).where(BookingRoute.booking_code == pnr)):
            break
        pnr = generate_pnr()
    first, last = ordered[0], ordered[-1]
    expiration = min(now + dt.timedelta(minutes=settings.booking_ttl_minutes), first.departure_utc)
    booking = BookingRoute(
        booking_code=pnr,
        route_code=generate_route_code(first.source_airport.iata_code, last.dest_airport.iata_code,
                                       first.departure_date),
        booking_status=BookingStatus.pending,
        booking_datetime=now,
        expiration_datetime=expiration,
        buyer_id=buyer.buyer_id,
    )
    session.add(booking)
    await session.flush()

    # 6. Электронные билеты (стоимость вычисляет триггер trg_ticket_price)
    for seg in data.segments:
        for passenger, seat in zip(passengers, seg.seats):
            session.add(Ticket(
                ticket_number=await next_ticket_number(session),
                seat_number=seat,
                passenger_id=passenger.passenger_id,
                flight_id=seg.flight_id,
                booking_route_id=booking.booking_route_id,
                ticket_rate_id=seg.ticket_rate_id,
            ))

    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        if "flight_id" in str(exc.orig) and "seat_number" in str(exc.orig):
            raise ConflictError("Выбранное место уже занято другим покупателем. Выберите другое", code="seat_taken")
        raise ConflictError("Не удалось сохранить бронирование: нарушение целостности данных")
    except DBAPIError as exc:  # исключение триггера контроля вместимости (SQLSTATE AT001)
        await session.rollback()
        if pg_error_info(exc)[0] == NO_SEATS_SQLSTATE:
            raise NoSeatsError()
        raise
    return pnr


# -----------------------------------------------------------------------------
#  Аннулирование и отмена
# -----------------------------------------------------------------------------
async def _release_tickets(session: AsyncSession, booking_ids: Sequence[int]) -> None:
    """Удаляет билеты бронирований; триггер БД освобождает места на рейсах."""
    if booking_ids:
        await session.execute(delete(Ticket).where(Ticket.booking_route_id.in_(list(booking_ids))))


async def expire_overdue_bookings(session: AsyncSession, buyer_id: Optional[int] = None) -> int:
    """
    Аннулирует неоплаченные бронирования с истёкшим сроком действия
    и освобождает места (ТЗ п. 4.2.4). Возвращает количество аннулированных.
    """
    stmt = (
        select(BookingRoute.booking_route_id)
        .where(BookingRoute.booking_status == BookingStatus.pending,
               BookingRoute.expiration_datetime <= utcnow())
        .with_for_update(skip_locked=True)
    )
    if buyer_id is not None:
        stmt = stmt.where(BookingRoute.buyer_id == buyer_id)
    ids = list((await session.scalars(stmt)).all())
    if ids:
        await _release_tickets(session, ids)
        await session.execute(
            update(BookingRoute).where(BookingRoute.booking_route_id.in_(ids))
            .values(booking_status=BookingStatus.cancelled)
        )
    await session.commit()
    return len(ids)


async def _load_booking(session: AsyncSession, code: str, buyer_id: Optional[int], lock: bool = False) -> BookingRoute:
    """Загружает бронирование покупателя по PNR со всеми связями."""
    stmt = select(BookingRoute).where(BookingRoute.booking_code == code.strip().upper())
    if buyer_id is not None:
        stmt = stmt.where(BookingRoute.buyer_id == buyer_id)
    if lock:
        stmt = stmt.with_for_update(of=BookingRoute)
    stmt = stmt.options(
        selectinload(BookingRoute.tickets).options(
            joinedload(Ticket.passenger),
            joinedload(Ticket.rate),
            joinedload(Ticket.flight).options(
                joinedload(Flight.source_airport),
                joinedload(Flight.dest_airport),
                joinedload(Flight.aircraft).joinedload(Aircraft.aircompany),
            ),
        ),
        selectinload(BookingRoute.payment),
    ).execution_options(populate_existing=True)
    booking = await session.scalar(stmt)
    if booking is None:
        raise NotFoundError("Бронирование не найдено")
    return booking


def _is_expired(booking: BookingRoute) -> bool:
    return booking.booking_status == BookingStatus.pending and booking.expiration_datetime <= utcnow()


async def get_booking(session: AsyncSession, buyer: Buyer, code: str, lock: bool = False) -> BookingRoute:
    """Бронирование покупателя; просроченное — предварительно аннулируется."""
    booking = await _load_booking(session, code, buyer.buyer_id, lock=lock)
    if _is_expired(booking):
        await expire_overdue_bookings(session, buyer.buyer_id)
        booking = await _load_booking(session, code, buyer.buyer_id, lock=lock)
    return booking


async def cancel_booking(session: AsyncSession, buyer: Buyer, code: str):
    """
    Отмена бронирования покупателем:
      * ожидающее оплаты — отменяется, места освобождаются;
      * оплаченное — только если все тарифы возвратные и рейс не вылетел;
        платёж помечается как возвращённый.
    """
    from app.schemas.booking import BookingCancelOut

    booking = await get_booking(session, buyer, code, lock=True)
    if booking.booking_status == BookingStatus.cancelled:
        raise ConflictError("Бронирование уже отменено")
    refunded = False
    if booking.booking_status == BookingStatus.confirmed:
        if any(t.flight.departure_utc <= utcnow() for t in booking.tickets):
            raise ConflictError("Рейс уже выполнен — отмена невозможна")
        if not all(t.rate.refundable for t in booking.tickets):
            raise ConflictError("Тариф не предусматривает возврат — отмена оплаченного бронирования невозможна",
                                code="non_refundable")
        if booking.payment is not None:
            booking.payment.payment_status = PaymentStatus.refunded
        refunded = True
    await _release_tickets(session, [booking.booking_route_id])
    booking.booking_status = BookingStatus.cancelled
    await session.commit()
    return BookingCancelOut(
        booking_code=booking.booking_code,
        status=BookingStatus.cancelled,
        refunded=refunded,
        message="Бронирование отменено, средства будут возвращены" if refunded else "Бронирование отменено",
    )


# -----------------------------------------------------------------------------
#  Представление бронирований
# -----------------------------------------------------------------------------
def ticket_out(ticket: Ticket) -> TicketOut:
    """Данные электронного билета."""
    f, p, r = ticket.flight, ticket.passenger, ticket.rate
    return TicketOut(
        ticket_number=ticket.ticket_number,
        issue_date=ticket.issue_date,
        seat_number=ticket.seat_number,
        total_price=ticket.total_price,
        currency=r.currency.strip(),
        passenger_name=f"{p.last_name} {p.first_name}",
        passport_number=p.passport_number,
        flight_id=f.flight_id,
        flight_number=f.flight_number,
        airline=f.aircraft.aircompany.name,
        airline_code=f.aircraft.aircompany.iata_code,
        origin=f.source_airport.iata_code,
        origin_city=f.source_airport.city,
        destination=f.dest_airport.iata_code,
        destination_city=f.dest_airport.city,
        departure=f.departure_local,
        arrival=f.arrival_local,
        rate_code=r.rate_code,
        class_type=r.class_type,
        hand_baggage_kg=r.hand_baggage_kg,
        baggage_allowance_kg=r.baggage_allowance_kg,
        refundable=r.refundable,
        exchangeable=r.exchangeable,
    )


def _route_string(booking: BookingRoute) -> str:
    """Маршрут вида «SVO → LED → AER» (для отменённых — из кода маршрута)."""
    flights: List[Flight] = []
    for t in sorted(booking.tickets, key=lambda t: t.flight.departure_utc):
        if t.flight not in flights:
            flights.append(t.flight)
    if flights:
        points = [flights[0].source_airport.iata_code] + [f.dest_airport.iata_code for f in flights]
        return " → ".join(points)
    code = booking.route_code
    return f"{code[:3]} → {code[3:6]}" if len(code) >= 6 else code


def booking_amount_rub(booking: BookingRoute, rates: Dict[str, Decimal]) -> Decimal:
    """Сумма к оплате в рублях."""
    total = sum((to_rub(t.total_price, t.rate.currency, rates) for t in booking.tickets), Decimal(0))
    if total == 0 and booking.payment is not None:
        total = booking.payment.amount
    return total


def payment_out(booking: BookingRoute) -> Optional[PaymentOut]:
    p = booking.payment
    if p is None:
        return None
    return PaymentOut(
        payment_number=p.payment_number, amount=p.amount, currency=p.currency.strip(), method=p.method,
        payment_status=p.payment_status, payment_datetime=p.payment_datetime,
    )


async def booking_out(session: AsyncSession, booking: BookingRoute, message: Optional[str] = None) -> BookingOut:
    """Полное представление бронирования."""
    rates = await load_currency_rates(session)
    now = utcnow()
    pending = booking.booking_status == BookingStatus.pending
    tickets_sorted = sorted(booking.tickets, key=lambda t: (t.flight.departure_utc, t.ticket_number))
    can_cancel = pending or (
        booking.booking_status == BookingStatus.confirmed
        and bool(booking.tickets)
        and all(t.rate.refundable for t in booking.tickets)
        and all(t.flight.departure_utc > now for t in booking.tickets)
    )
    if message is None and booking.booking_status == BookingStatus.cancelled and not booking.tickets:
        message = "Бронирование отменено, места освобождены"
    return BookingOut(
        booking_code=booking.booking_code,
        route_code=booking.route_code,
        status=booking.booking_status,
        status_title=BOOKING_STATUS_TITLES[booking.booking_status],
        booking_datetime=booking.booking_datetime,
        expiration_datetime=booking.expiration_datetime,
        seconds_to_expire=max(0, int((booking.expiration_datetime - now).total_seconds())) if pending else None,
        route=_route_string(booking),
        total_amount_rub=booking_amount_rub(booking, rates),
        tickets=[ticket_out(t) for t in tickets_sorted],
        payment=payment_out(booking),
        can_pay=pending and booking.expiration_datetime > now,
        can_cancel=can_cancel,
        message=message,
    )


async def list_bookings(
    session: AsyncSession,
    buyer: Buyer,
    status: Optional[BookingStatus] = None,
    date_from: Optional[dt.date] = None,
    date_to: Optional[dt.date] = None,
) -> List[BookingSummary]:
    """История бронирований покупателя с фильтрацией по статусу и дате создания."""
    await expire_overdue_bookings(session, buyer.buyer_id)
    stmt = (
        select(BookingRoute)
        .where(BookingRoute.buyer_id == buyer.buyer_id)
        .options(
            selectinload(BookingRoute.tickets).options(
                joinedload(Ticket.rate),
                joinedload(Ticket.flight).options(joinedload(Flight.source_airport), joinedload(Flight.dest_airport)),
            ),
            selectinload(BookingRoute.payment),
        )
        .order_by(BookingRoute.booking_datetime.desc())
    )
    if status is not None:
        stmt = stmt.where(BookingRoute.booking_status == status)
    if date_from is not None:
        stmt = stmt.where(func.date(BookingRoute.booking_datetime) >= date_from)
    if date_to is not None:
        stmt = stmt.where(func.date(BookingRoute.booking_datetime) <= date_to)
    rates = await load_currency_rates(session)
    result = []
    for b in (await session.scalars(stmt)).all():
        first = min(b.tickets, key=lambda t: t.flight.departure_utc) if b.tickets else None
        result.append(BookingSummary(
            booking_code=b.booking_code,
            status=b.booking_status,
            status_title=BOOKING_STATUS_TITLES[b.booking_status],
            booking_datetime=b.booking_datetime,
            expiration_datetime=b.expiration_datetime,
            route=_route_string(b),
            first_departure=first.flight.departure_local if first else None,
            passengers=len({t.passenger_id for t in b.tickets}),
            tickets=len(b.tickets),
            total_amount_rub=booking_amount_rub(b, rates),
            payment_status=b.payment.payment_status if b.payment else None,
        ))
    return result


async def get_ticket(session: AsyncSession, buyer: Buyer, ticket_number: str) -> TicketOut:
    """Электронный билет покупателя по номеру."""
    stmt = (
        select(Ticket)
        .join(BookingRoute)
        .where(Ticket.ticket_number == ticket_number, BookingRoute.buyer_id == buyer.buyer_id)
        .options(
            joinedload(Ticket.passenger), joinedload(Ticket.rate),
            joinedload(Ticket.flight).options(
                joinedload(Flight.source_airport), joinedload(Flight.dest_airport),
                joinedload(Flight.aircraft).joinedload(Aircraft.aircompany),
            ),
        )
    )
    ticket = await session.scalar(stmt)
    if ticket is None:
        raise NotFoundError("Билет не найден")
    return ticket_out(ticket)
