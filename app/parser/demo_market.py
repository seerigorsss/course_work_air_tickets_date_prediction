"""
Данные для демонстрационного источника цен: какие рейсы «продаются»
и от какого базового уровня считается их цена.

Демо-источник моделирует рынок для рейсов из расписания системы, поэтому
собранная статистика относится к конкретным рейсам (номер рейса, маршрут,
авиакомпания) и может использоваться для рекомендаций по каждому рейсу.
"""
from decimal import Decimal
from typing import Dict, List, NamedTuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AirCompany, Aircraft, ClassType, Flight, TicketRate
from app.services.common import load_currency_rates, to_rub


class TrackedFlight(NamedTuple):
    """Регулярный рейс: номер, маршрут и авиакомпания."""

    flight_number: str
    source_airport_id: int
    dest_airport_id: int
    carrier: str
    aircompany_id: int


async def airline_base_fares(session: AsyncSession) -> Dict[int, float]:
    """Самый дешёвый эконом-тариф каждой авиакомпании с налогами, в рублях."""
    rates = await load_currency_rates(session)
    result: Dict[int, Decimal] = {}
    stmt = select(TicketRate).where(TicketRate.class_type == ClassType.Economy)
    for rate in (await session.scalars(stmt)).all():
        price = to_rub(rate.total_price, rate.currency, rates)
        if price > 0 and (rate.aircompany_id not in result or price < result[rate.aircompany_id]):
            result[rate.aircompany_id] = price
    return {k: float(v) for k, v in result.items()}


async def tracked_flights(session: AsyncSession) -> List[TrackedFlight]:
    """Все регулярные рейсы расписания (уникальные сочетания «номер + маршрут»)."""
    stmt = (
        select(Flight.flight_number, Flight.source_airport_id, Flight.dest_airport_id,
               AirCompany.iata_code, AirCompany.aircompany_id)
        .join(Aircraft, Aircraft.aircraft_id == Flight.aircraft_id)
        .join(AirCompany, AirCompany.aircompany_id == Aircraft.aircompany_id)
        .distinct()
        .order_by(Flight.flight_number)
    )
    seen = set()
    flights: List[TrackedFlight] = []
    for number, src, dst, carrier, airline_id in (await session.execute(stmt)).all():
        key = (number, src, dst)
        if key not in seen:
            seen.add(key)
            flights.append(TrackedFlight(number, src, dst, carrier.strip(), airline_id))
    return flights
