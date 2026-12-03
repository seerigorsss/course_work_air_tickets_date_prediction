"""
Административные операции: справочники и управление расписанием рейсов
(ТЗ п. 4.1.1.2).
"""
import datetime as dt
from typing import List, Optional, Tuple

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.errors import ConflictError, NotFoundError, ValidationFailed
from app.models import AirCompany, Aircraft, Airport, Flight, TicketRate
from app.schemas.admin import AircraftIn, FlightAdminOut, FlightIn
from app.services.crud import CrudService, integrity_to_app_error
from app.utils.timeutil import local_to_utc

# --- Справочники: экземпляры обобщённого CRUD-сервиса --------------------------
aircompanies = CrudService(AirCompany, "Авиакомпания", search_fields=("name", "iata_code", "country"), order_by="name")
airports = CrudService(Airport, "Аэропорт", search_fields=("name", "iata_code", "city", "country"), order_by="city")
aircraft = CrudService(Aircraft, "Воздушное судно", search_fields=("tail_number", "model", "manufacturer"),
                       order_by="tail_number")
ticket_rates = CrudService(TicketRate, "Тарифный план", search_fields=("rate_code",), order_by="rate_code")


async def update_aircraft(session: AsyncSession, aircraft_id: int, data: AircraftIn) -> Aircraft:
    """
    Изменяет воздушное судно. При изменении вместимости пересчитывает
    число свободных мест на рейсах этого ВС; уменьшение вместимости ниже
    числа уже проданных билетов запрещено.
    """
    obj = await aircraft.get(session, aircraft_id)
    max_booked = await session.scalar(
        select(func.coalesce(func.max(Flight.booked_seats), 0)).where(Flight.aircraft_id == aircraft_id)
    )
    if data.total_capacity < (max_booked or 0):
        raise ConflictError(f"Вместимость меньше числа проданных билетов на рейсах этого ВС ({max_booked})")
    result = await aircraft.update(session, obj.aircraft_id, data.model_dump())
    await session.execute(
        update(Flight).where(Flight.aircraft_id == aircraft_id)
        .values(available_seats=data.total_capacity - Flight.booked_seats)
    )
    await session.commit()
    return result


# --- Рейсы ----------------------------------------------------------------------
def flight_admin_out(f: Flight) -> FlightAdminOut:
    """Представление рейса для административной панели."""
    return FlightAdminOut(
        flight_id=f.flight_id,
        flight_number=f.flight_number,
        departure_date=f.departure_date,
        departure_time=f.departure_time,
        arrival_date=f.arrival_date,
        arrival_time=f.arrival_time,
        source_airport_id=f.source_airport_id,
        dest_airport_id=f.dest_airport_id,
        aircraft_id=f.aircraft_id,
        origin=f"{f.source_airport.iata_code} {f.source_airport.city}",
        destination=f"{f.dest_airport.iata_code} {f.dest_airport.city}",
        airline=f.aircraft.aircompany.name,
        aircraft_model=f.aircraft.model,
        tail_number=f.aircraft.tail_number,
        capacity=f.aircraft.total_capacity,
        available_seats=f.available_seats,
        booked_seats=f.booked_seats,
        duration_minutes=f.duration_minutes,
    )


def _flight_query():
    return select(Flight).options(
        joinedload(Flight.source_airport),
        joinedload(Flight.dest_airport),
        joinedload(Flight.aircraft).joinedload(Aircraft.aircompany),
    )


async def list_flights(
    session: AsyncSession,
    date_from: Optional[dt.date] = None,
    date_to: Optional[dt.date] = None,
    aircompany_id: Optional[int] = None,
    q: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
) -> Tuple[int, List[FlightAdminOut]]:
    """Расписание рейсов с фильтрами."""
    stmt = select(Flight.flight_id)
    if date_from:
        stmt = stmt.where(Flight.departure_date >= date_from)
    if date_to:
        stmt = stmt.where(Flight.departure_date <= date_to)
    if aircompany_id:
        stmt = stmt.join(Aircraft, Aircraft.aircraft_id == Flight.aircraft_id).where(
            Aircraft.aircompany_id == aircompany_id)
    if q:
        stmt = stmt.where(Flight.flight_number.ilike(f"%{q.strip().replace(' ', '')}%"))
    total = await session.scalar(select(func.count()).select_from(stmt.subquery()))
    ids = select(stmt.subquery().c.flight_id)
    rows = (await session.scalars(
        _flight_query().where(Flight.flight_id.in_(ids))
        .order_by(Flight.departure_date, Flight.departure_time, Flight.flight_number)
        .limit(limit).offset(offset)
    )).unique().all()
    return int(total or 0), [flight_admin_out(f) for f in rows]


async def get_flight_admin(session: AsyncSession, flight_id: int) -> Flight:
    flight = await session.scalar(_flight_query().where(Flight.flight_id == flight_id))
    if flight is None:
        raise NotFoundError("Рейс не найден")
    return flight


async def _validate_flight(session: AsyncSession, data: FlightIn) -> Aircraft:
    """Проверяет существование аэропортов/ВС и корректность времени."""
    src = await session.get(Airport, data.source_airport_id)
    dst = await session.get(Airport, data.dest_airport_id)
    if src is None or dst is None:
        raise ValidationFailed("Аэропорт вылета или назначения не найден")
    ac = await session.get(Aircraft, data.aircraft_id)
    if ac is None:
        raise ValidationFailed("Воздушное судно не найдено")
    airline = await session.get(AirCompany, ac.aircompany_id)
    if not data.flight_number.startswith(airline.iata_code.strip()):
        raise ValidationFailed(
            f"Номер рейса должен начинаться с IATA-кода авиакомпании ВС ({airline.iata_code}), например "
            f"{airline.iata_code}1234")
    dep = local_to_utc(dt.datetime.combine(data.departure_date, data.departure_time), src.timezone)
    arr = local_to_utc(dt.datetime.combine(data.arrival_date, data.arrival_time), dst.timezone)
    duration_h = (arr - dep).total_seconds() / 3600
    if duration_h <= 0:
        raise ValidationFailed("Время прилёта должно быть позже времени вылета (с учётом часовых поясов)")
    if duration_h > 24:
        raise ValidationFailed("Длительность полёта не может превышать 24 часа")
    return ac


async def _commit_flight(session: AsyncSession) -> None:
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise integrity_to_app_error(exc, "Рейс")


async def create_flight(session: AsyncSession, data: FlightIn) -> FlightAdminOut:
    """Добавляет рейс в расписание; свободных мест = вместимость ВС."""
    ac = await _validate_flight(session, data)
    flight = Flight(**data.model_dump(), available_seats=ac.total_capacity, booked_seats=0)
    session.add(flight)
    await _commit_flight(session)
    return flight_admin_out(await get_flight_admin(session, flight.flight_id))


async def update_flight(session: AsyncSession, flight_id: int, data: FlightIn) -> FlightAdminOut:
    """Изменяет расписание рейса и/или назначенное ВС."""
    flight = await get_flight_admin(session, flight_id)
    ac = await _validate_flight(session, data)
    if ac.total_capacity < flight.booked_seats:
        raise ConflictError(
            f"Вместимость ВС ({ac.total_capacity}) меньше числа проданных билетов ({flight.booked_seats})")
    if flight.booked_seats and (data.source_airport_id != flight.source_airport_id
                                or data.dest_airport_id != flight.dest_airport_id):
        raise ConflictError("Нельзя изменить аэропорты рейса, на который проданы билеты")
    for key, value in data.model_dump().items():
        setattr(flight, key, value)
    flight.available_seats = ac.total_capacity - flight.booked_seats
    await _commit_flight(session)
    session.expunge(flight)
    return flight_admin_out(await get_flight_admin(session, flight_id))


async def delete_flight(session: AsyncSession, flight_id: int) -> None:
    """Удаляет рейс, если на него нет билетов."""
    flight = await get_flight_admin(session, flight_id)
    if flight.booked_seats:
        raise ConflictError("Удаление невозможно: на рейс проданы билеты")
    await session.delete(flight)
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise integrity_to_app_error(exc, "Рейс", deleting=True)
