"""
Поиск рейсов, фильтрация и сортировка результатов (ТЗ п. 4.1.1.1).

Алгоритм:
  1. Пункты отправления/назначения разрешаются в списки аэропортов
     (город → все его аэропорты, IATA-код → один аэропорт).
  2. Рекурсивный SQL-запрос (развитие «Запроса 3» курсовой работы по БД)
     строит маршруты: прямые рейсы и рейсы с пересадками. Время стыковки
     проверяется в UTC с учётом часовых поясов аэропортов.
  3. Для каждого сегмента подбирается самый дешёвый тариф авиакомпании,
     удовлетворяющий фильтрам (класс, багаж, возврат); цены приводятся
     к рублям для сравнения.
  4. Результаты фильтруются по авиакомпаниям и сортируются.
"""
import datetime as dt
from decimal import Decimal
from typing import Dict, Iterable, List, Optional, Sequence

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.config import get_settings
from app.errors import NotFoundError, ValidationFailed
from app.models import Aircraft, ClassType, Flight, Ticket, TicketRate
from app.schemas.flight import (
    AircraftBrief, AirlineBrief, AirportBrief, FareOut, FlightDetailOut, ItineraryOut, SearchResponse, SegmentOut,
)
from app.services.common import describe_place, load_currency_rates, resolve_airports, to_rub
from app.services.seatmap import build_seat_map
from app.utils.timeutil import utcnow

#: Максимальное количество вариантов в выдаче.
MAX_RESULTS = 100

_ROUTES_SQL = text(
    """
    WITH RECURSIVE legs AS (
        SELECT f.flight_id, f.source_airport_id, f.dest_airport_id, f.departure_date,
               (f.departure_date + f.departure_time) AT TIME ZONE s.timezone AS dep_utc,
               (f.arrival_date + f.arrival_time)     AT TIME ZONE d.timezone AS arr_utc
          FROM flight f
          JOIN airport s ON s.airport_id = f.source_airport_id
          JOIN airport d ON d.airport_id = f.dest_airport_id
         WHERE f.departure_date BETWEEN :date AND :date_to
           AND f.available_seats >= :pax
    ),
    route AS (
        -- базовая часть: первый сегмент из аэропорта отправления в заданную дату
        SELECT ARRAY[l.flight_id]                          AS path,
               ARRAY[l.source_airport_id, l.dest_airport_id] AS visited,
               l.dest_airport_id                           AS cur,
               l.dep_utc                                   AS first_dep,
               l.arr_utc                                   AS last_arr,
               0                                           AS stops
          FROM legs l
         WHERE l.source_airport_id = ANY(:origins)
           AND l.departure_date = :date
           AND l.dep_utc > :now
        UNION ALL
        -- рекурсивная часть: следующий сегмент с допустимым временем стыковки
        SELECT r.path || l.flight_id,
               r.visited || l.dest_airport_id,
               l.dest_airport_id,
               r.first_dep,
               l.arr_utc,
               r.stops + 1
          FROM route r
          JOIN legs l ON l.source_airport_id = r.cur
         WHERE r.stops < :max_stops
           AND NOT (r.cur = ANY(:dests))
           AND l.dep_utc >= r.last_arr + make_interval(mins => :min_conn)
           AND l.dep_utc <= r.last_arr + make_interval(hours => :max_conn)
           AND NOT (l.dest_airport_id = ANY(r.visited))
           AND NOT (l.dest_airport_id = ANY(:origins))
    )
    SELECT path, stops
      FROM route
     WHERE cur = ANY(:dests)
     ORDER BY stops, last_arr - first_dep
     LIMIT :limit
    """
)


# -----------------------------------------------------------------------------
#  Преобразования ORM → схемы ответа
# -----------------------------------------------------------------------------
def fare_out(rate: TicketRate, rates: Dict[str, Decimal]) -> FareOut:
    """Тариф с итоговой ценой в валюте тарифа и в рублях."""
    total = rate.total_price
    return FareOut(
        ticket_rate_id=rate.ticket_rate_id,
        rate_code=rate.rate_code,
        class_type=rate.class_type,
        base_price=rate.base_price,
        tax_percent=rate.tax_percent,
        total_price=total,
        currency=rate.currency.strip(),
        total_price_rub=to_rub(total, rate.currency, rates),
        hand_baggage_kg=rate.hand_baggage_kg,
        baggage_allowance_kg=rate.baggage_allowance_kg,
        refundable=rate.refundable,
        exchangeable=rate.exchangeable,
    )


def segment_out(flight: Flight, fare: Optional[FareOut] = None) -> SegmentOut:
    """Сегмент маршрута (рейс с загруженными связями)."""
    return SegmentOut(
        flight_id=flight.flight_id,
        flight_number=flight.flight_number,
        airline=AirlineBrief.model_validate(flight.aircraft.aircompany),
        aircraft=AircraftBrief.model_validate(flight.aircraft),
        origin=AirportBrief.model_validate(flight.source_airport),
        destination=AirportBrief.model_validate(flight.dest_airport),
        departure=flight.departure_local,
        arrival=flight.arrival_local,
        duration_minutes=flight.duration_minutes,
        available_seats=flight.available_seats,
        fare=fare,
    )


def _flight_load_options():
    """Опции жадной загрузки связей рейса."""
    return (
        joinedload(Flight.source_airport),
        joinedload(Flight.dest_airport),
        joinedload(Flight.aircraft).joinedload(Aircraft.aircompany),
    )


async def load_flights(session: AsyncSession, flight_ids: Iterable[int]) -> Dict[int, Flight]:
    """Загружает рейсы со связями; результат — словарь по id."""
    ids = list(set(flight_ids))
    if not ids:
        return {}
    stmt = select(Flight).where(Flight.flight_id.in_(ids)).options(*_flight_load_options())
    return {f.flight_id: f for f in (await session.scalars(stmt)).unique().all()}


def _pick_fare(
    candidates: Sequence[FareOut],
    class_type: Optional[ClassType],
    baggage: Optional[bool],
    refundable: Optional[bool],
) -> Optional[FareOut]:
    """Самый дешёвый тариф, удовлетворяющий фильтрам."""
    suitable = [
        f for f in candidates
        if (class_type is None or f.class_type == class_type)
        and (baggage is None or (f.baggage_allowance_kg > 0) == baggage)
        and (refundable is None or f.refundable == refundable)
    ]
    return min(suitable, key=lambda f: f.total_price_rub) if suitable else None


# -----------------------------------------------------------------------------
#  Поиск
# -----------------------------------------------------------------------------
async def search_flights(
    session: AsyncSession,
    origin: str,
    destination: str,
    date: dt.date,
    passengers: int = 1,
    airlines: Optional[List[str]] = None,
    class_type: Optional[ClassType] = None,
    max_stops: int = 1,
    baggage: Optional[bool] = None,
    refundable: Optional[bool] = None,
    sort: str = "price",
) -> SearchResponse:
    """Ищет варианты перелёта с учётом фильтров и сортировки."""
    settings = get_settings()
    today = dt.date.today()
    if date < today:
        raise ValidationFailed("Дата вылета не может быть в прошлом")
    if date > today + dt.timedelta(days=365):
        raise ValidationFailed("Поиск доступен не более чем на год вперёд")
    if not 1 <= passengers <= 9:
        raise ValidationFailed("Количество пассажиров — от 1 до 9")
    max_stops = max(0, min(int(max_stops), 2))

    origins = await resolve_airports(session, origin)
    dests = await resolve_airports(session, destination)
    origin_ids = [a.airport_id for a in origins]
    dest_ids = [a.airport_id for a in dests]
    if set(origin_ids) & set(dest_ids) or origins[0].city == dests[0].city:
        raise ValidationFailed("Пункты отправления и назначения должны различаться")

    rows = (await session.execute(_ROUTES_SQL, {
        "date": date,
        "date_to": date + dt.timedelta(days=2),
        "pax": passengers,
        "origins": origin_ids,
        "dests": dest_ids,
        "now": utcnow(),
        "max_stops": max_stops,
        "min_conn": settings.min_connection_minutes,
        "max_conn": settings.max_connection_hours,
        "limit": 500,
    })).all()

    flights = await load_flights(session, (fid for row in rows for fid in row.path))
    airline_ids = {f.aircraft.aircompany_id for f in flights.values()}
    rates = await load_currency_rates(session)
    fares_by_airline: Dict[int, List[FareOut]] = {}
    if airline_ids:
        stmt = select(TicketRate).where(TicketRate.aircompany_id.in_(airline_ids))
        for rate in (await session.scalars(stmt)).all():
            fares_by_airline.setdefault(rate.aircompany_id, []).append(fare_out(rate, rates))

    airline_filter = {a.strip().upper() for a in (airlines or []) if a.strip()}
    items: List[ItineraryOut] = []
    seen_airlines: Dict[str, AirlineBrief] = {}

    for row in rows:
        segment_flights = [flights[fid] for fid in row.path]
        segments: List[SegmentOut] = []
        for f in segment_flights:
            fare = _pick_fare(fares_by_airline.get(f.aircraft.aircompany_id, []), class_type, baggage, refundable)
            if fare is None:
                break
            segments.append(segment_out(f, fare))
        if len(segments) != len(segment_flights):
            continue  # хотя бы для одного сегмента нет подходящего тарифа
        codes = [s.airline.iata_code for s in segments]
        for s in segments:
            seen_airlines.setdefault(s.airline.iata_code, s.airline)
        if airline_filter and not set(codes) <= airline_filter:
            continue

        per_pax = sum((s.fare.total_price_rub for s in segments), Decimal(0))
        classes = {s.fare.class_type for s in segments}
        items.append(ItineraryOut(
            segments=segments,
            stops=row.stops,
            departure=segments[0].departure,
            arrival=segments[-1].arrival,
            duration_minutes=int(
                (segment_flights[-1].arrival_utc - segment_flights[0].departure_utc).total_seconds() // 60
            ),
            airlines=sorted(set(codes)),
            class_type=classes.pop() if len(classes) == 1 else None,
            has_baggage=all(s.fare.baggage_allowance_kg > 0 for s in segments),
            refundable=all(s.fare.refundable for s in segments),
            price_per_passenger_rub=per_pax,
            total_price_rub=per_pax * passengers,
        ))

    sort_keys = {
        "price": lambda i: (i.price_per_passenger_rub, i.departure),
        "departure": lambda i: (i.departure, i.price_per_passenger_rub),
        "duration": lambda i: (i.duration_minutes, i.price_per_passenger_rub),
    }
    if sort not in sort_keys:
        raise ValidationFailed("Сортировка: price, departure или duration")
    items.sort(key=sort_keys[sort])
    items = items[:MAX_RESULTS]

    return SearchResponse(
        origin=describe_place(origins),
        destination=describe_place(dests),
        date=date,
        passengers=passengers,
        count=len(items),
        items=items,
        airlines=sorted(seen_airlines.values(), key=lambda a: a.name),
        message=None if items else "Рейсы по заданным параметрам не найдены",
    )


# -----------------------------------------------------------------------------
#  Детальная информация о рейсе
# -----------------------------------------------------------------------------
async def get_flight(session: AsyncSession, flight_id: int) -> Flight:
    """Рейс со всеми связями или ``NotFoundError``."""
    flights = await load_flights(session, [flight_id])
    if flight_id not in flights:
        raise NotFoundError("Рейс не найден")
    return flights[flight_id]


async def occupied_seats(session: AsyncSession, flight_id: int) -> List[str]:
    """Список занятых мест рейса."""
    return list((await session.scalars(select(Ticket.seat_number).where(Ticket.flight_id == flight_id))).all())


async def flight_details(session: AsyncSession, flight_id: int) -> FlightDetailOut:
    """Номер, авиакомпания, ВС, схема салона, время, тарифные планы."""
    flight = await get_flight(session, flight_id)
    rates = await load_currency_rates(session)
    fare_rows = (await session.scalars(
        select(TicketRate)
        .where(TicketRate.aircompany_id == flight.aircraft.aircompany_id)
        .order_by(TicketRate.class_type, TicketRate.base_price)
    )).all()
    seat_map = build_seat_map(
        flight.flight_id, flight.aircraft.seatmap, flight.aircraft.total_capacity,
        await occupied_seats(session, flight.flight_id),
    )
    seg = segment_out(flight)
    return FlightDetailOut(
        flight_id=flight.flight_id,
        flight_number=flight.flight_number,
        airline=seg.airline,
        aircraft=seg.aircraft,
        tail_number=flight.aircraft.tail_number,
        origin=seg.origin,
        destination=seg.destination,
        departure=seg.departure,
        arrival=seg.arrival,
        duration_minutes=seg.duration_minutes,
        available_seats=flight.available_seats,
        booked_seats=flight.booked_seats,
        fares=[fare_out(r, rates) for r in fare_rows],
        seatmap=seat_map,
    )
