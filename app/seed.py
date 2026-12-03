"""
Заполнение БД демонстрационными данными.

Создаются справочники, расписание рейсов (прошедшие и будущие дни),
покупатели, бронирования с билетами и оплатами (для отчётов) и история
наблюдений цен (для анализа цен), сгенерированная по модели
демонстрационного источника, — как если бы парсер работал несколько месяцев.
"""
import datetime as dt
import random
from decimal import Decimal
from typing import Dict, List, Set, Tuple

from sqlalchemy import delete, func, insert, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app import seed_data as D
from app.models import (
    AirCompany, Aircraft, Airport, BookingRoute, BookingStatus, Buyer, ClassType, Flight, ParserSettings, Passenger,
    Payment, PaymentMethod, PaymentStatus, PriceObservation, Ticket, TicketRate,
)
from app.parser.demo_market import airline_base_fares, tracked_flights
from app.parser.demo_pricing import demo_flight_price
from app.security import hash_password
from app.services.common import generate_pnr, generate_route_code, load_currency_rates, to_rub
from app.services.seatmap import all_seats
from app.utils.timeutil import local_to_utc, utc_to_local, utcnow

DEMO_BUYER_EMAIL = "demo@example.com"
DEMO_BUYER_PASSWORD = "demo123"


def _person(rng: random.Random) -> Tuple[str, str]:
    """Случайные имя и фамилия (фамилия согласуется с полом)."""
    i = rng.randrange(len(D.FIRST_NAMES))
    last = rng.choice(D.LAST_NAMES)
    return D.FIRST_NAMES[i], last + ("а" if i >= 10 else "")


async def seed_reference(session: AsyncSession) -> None:
    """Авиакомпании, аэропорты, воздушные суда, тарифы."""
    for iata, name, country, founded, site, phone in D.AIRCOMPANIES:
        session.add(AirCompany(iata_code=iata, name=name, country=country,
                               founding_date=dt.date.fromisoformat(founded), website=site, phone=phone))
    for iata, name, country, city, lat, lon, tz, terminals, runways in D.AIRPORTS:
        session.add(Airport(iata_code=iata, name=name, country=country, city=city, latitude=Decimal(str(lat)),
                            longitude=Decimal(str(lon)), timezone=tz, terminal_count=terminals,
                            runway_count=runways))
    await session.flush()
    airlines = {a.iata_code: a.aircompany_id for a in (await session.scalars(select(AirCompany))).all()}
    for tail, model, maker, cap, seatmap, airline in D.AIRCRAFT:
        session.add(Aircraft(tail_number=tail, model=model, manufacturer=maker, total_capacity=cap,
                             seatmap=seatmap, aircompany_id=airlines[airline]))
    for airline, code, cls, price, cur, tax, hand, bag, refund, exch in D.TICKET_RATES:
        session.add(TicketRate(aircompany_id=airlines[airline], rate_code=code, class_type=ClassType(cls),
                               base_price=Decimal(str(price)), currency=cur, tax_percent=Decimal(str(tax)),
                               hand_baggage_kg=hand, baggage_allowance_kg=bag, refundable=refund,
                               exchangeable=exch))
    await session.commit()


async def seed_flights(session: AsyncSession, past_days: int, future_days: int) -> int:
    """Ежедневное расписание по шаблону ``SCHEDULE`` (рейсы «туда» и «обратно»)."""
    airports = {a.iata_code: a for a in (await session.scalars(select(Airport))).all()}
    aircraft = (await session.scalars(select(Aircraft).order_by(Aircraft.aircraft_id))).all()
    airlines = {a.aircompany_id: a.iata_code for a in (await session.scalars(select(AirCompany))).all()}
    by_tail = {a.tail_number: a for a in aircraft}
    by_airline: Dict[str, List[Aircraft]] = {}
    for a in aircraft:
        by_airline.setdefault(airlines[a.aircompany_id], []).append(a)

    today = dt.date.today()
    rows = []
    for idx, (number, src, dst, dep_time, duration, tail) in enumerate(D.SCHEDULE):
        carrier = number[:2]
        fleet = by_airline[carrier]
        plane = by_tail[tail] if tail else fleet[idx % len(fleet)]
        back_number = number[:2] + str(int(number[2:]) + 1).zfill(len(number) - 2)
        for offset in range(-past_days, future_days + 1):
            day = today + dt.timedelta(days=offset)
            dep_local = dt.datetime.combine(day, dt.time.fromisoformat(dep_time))
            dep_utc = local_to_utc(dep_local, airports[src].timezone)
            arr_utc = dep_utc + dt.timedelta(minutes=duration)
            back_dep_utc = arr_utc + dt.timedelta(minutes=70)
            back_arr_utc = back_dep_utc + dt.timedelta(minutes=duration)
            for num, a, b, d_utc, a_utc in ((number, src, dst, dep_utc, arr_utc),
                                            (back_number, dst, src, back_dep_utc, back_arr_utc)):
                d_loc = utc_to_local(d_utc, airports[a].timezone)
                a_loc = utc_to_local(a_utc, airports[b].timezone)
                rows.append({
                    "flight_number": num, "departure_date": d_loc.date(), "departure_time": d_loc.time(),
                    "arrival_date": a_loc.date(), "arrival_time": a_loc.time(),
                    "available_seats": plane.total_capacity, "booked_seats": 0,
                    "source_airport_id": airports[a].airport_id, "dest_airport_id": airports[b].airport_id,
                    "aircraft_id": plane.aircraft_id,
                })
    # исключаем возможные дубликаты (номер + дата) на границах суток
    unique = {(r["flight_number"], r["departure_date"]): r for r in rows}
    await session.execute(insert(Flight), list(unique.values()))
    await session.commit()
    return len(unique)


async def seed_buyers(session: AsyncSession, rng: random.Random, count: int) -> List[int]:
    """Демо-покупатель и случайные покупатели."""
    pwd = hash_password(DEMO_BUYER_PASSWORD)
    session.add(Buyer(email=DEMO_BUYER_EMAIL, first_name="Игорь", last_name="Демонстрационный",
                      date_of_birth=dt.date(2003, 5, 14), nationality="RU", phone="+7 900 000-00-00",
                      password_hash=pwd))
    for i in range(1, count + 1):
        first, last = _person(rng)
        session.add(Buyer(email=f"buyer{i}@example.com", first_name=first, last_name=last,
                          date_of_birth=dt.date(1960, 1, 1) + dt.timedelta(days=rng.randint(0, 15000)),
                          nationality="RU", phone=f"+7{9000000000 + rng.randint(0, 999999999)}",
                          password_hash=pwd))
    await session.commit()
    return list((await session.scalars(select(Buyer.buyer_id).order_by(Buyer.buyer_id))).all())


async def seed_bookings(session: AsyncSession, rng: random.Random, buyer_ids: List[int],
                        past_days: int, bookings_count: int) -> int:
    """
    Бронирования с билетами и оплатами на прошедшие и ближайшие рейсы
    (данные для отчётов о продажах, загрузке и доходах).
    """
    today = dt.date.today()
    now = utcnow()
    rates = await load_currency_rates(session)
    flights = (await session.scalars(
        select(Flight).where(Flight.departure_date.between(today - dt.timedelta(days=past_days),
                                                           today + dt.timedelta(days=30)))
    )).all()
    if not flights:
        return 0
    planes = {a.aircraft_id: a for a in (await session.scalars(select(Aircraft))).all()}
    airports = {a.airport_id: a for a in (await session.scalars(select(Airport))).all()}
    fares: Dict[int, List[TicketRate]] = {}
    for r in (await session.scalars(select(TicketRate))).all():
        fares.setdefault(r.aircompany_id, []).append(r)

    passengers: List[Passenger] = []
    for i in range(max(60, bookings_count // 2)):
        first, last = _person(rng)
        p = Passenger(passport_number=f"{4500 + rng.randint(0, 499):04d}{100000 + i:06d}", first_name=first,
                      last_name=last, date_of_birth=dt.date(1955, 1, 1) + dt.timedelta(days=rng.randint(0, 22000)),
                      nationality="RU")
        session.add(p)
        passengers.append(p)
    await session.flush()

    occupied: Dict[int, Set[str]] = {}
    numbers = (await session.execute(
        text("SELECT nextval('flights.ticket_number_seq') FROM generate_series(1, :n)"), {"n": bookings_count * 4}
    )).scalars().all()
    number_iter = iter(numbers)
    created = 0
    for _ in range(bookings_count):
        flight = rng.choice(flights)
        plane = planes[flight.aircraft_id]
        src, dst = airports[flight.source_airport_id], airports[flight.dest_airport_id]
        dep_utc = local_to_utc(dt.datetime.combine(flight.departure_date, flight.departure_time), src.timezone)
        future = dep_utc > now
        booked_at = dep_utc - dt.timedelta(days=rng.uniform(1, 45), hours=rng.uniform(0, 12))
        if booked_at > now:
            booked_at = now - dt.timedelta(hours=rng.uniform(1, 72))
        roll = rng.random()
        if future:
            status = BookingStatus.confirmed if roll < 0.75 else (
                BookingStatus.pending if roll < 0.80 else BookingStatus.cancelled)
        else:
            status = BookingStatus.confirmed if roll < 0.85 else BookingStatus.cancelled
        pax = rng.choice([1, 1, 1, 2, 2, 3])
        rate = rng.choice(fares[plane.aircompany_id])
        free = [s for s in all_seats(plane.seatmap, plane.total_capacity) if s not in occupied.get(flight.flight_id, set())]
        if len(free) < pax:
            continue
        expiration = booked_at + dt.timedelta(minutes=30)
        if status == BookingStatus.pending:
            booked_at = now - dt.timedelta(minutes=5)
            expiration = now + dt.timedelta(minutes=25)
        booking = BookingRoute(
            booking_code=generate_pnr(),
            route_code=generate_route_code(src.iata_code, dst.iata_code, flight.departure_date),
            booking_status=status, booking_datetime=booked_at, expiration_datetime=expiration,
            buyer_id=rng.choice(buyer_ids),
        )
        session.add(booking)
        await session.flush()
        amount = to_rub(rate.total_price, rate.currency, rates) * pax
        if status != BookingStatus.cancelled:
            seats = rng.sample(free, pax)
            occupied.setdefault(flight.flight_id, set()).update(seats)
            for seat, passenger in zip(seats, rng.sample(passengers, pax)):
                session.add(Ticket(ticket_number=f"555{int(next(number_iter)):010d}", seat_number=seat,
                                   issue_date=booked_at.date(), passenger_id=passenger.passenger_id,
                                   flight_id=flight.flight_id, booking_route_id=booking.booking_route_id,
                                   ticket_rate_id=rate.ticket_rate_id))
        if status == BookingStatus.confirmed or (status == BookingStatus.cancelled and rng.random() < 0.4):
            session.add(Payment(
                payment_number=f"PAY{booking.booking_route_id:010d}", amount=amount, currency="RUB",
                method=rng.choice([PaymentMethod.card, PaymentMethod.card, PaymentMethod.sbp, PaymentMethod.transfer]),
                payment_status=PaymentStatus.success if status == BookingStatus.confirmed else PaymentStatus.refunded,
                payment_datetime=booked_at + dt.timedelta(minutes=rng.randint(1, 25)),
                booking_route_id=booking.booking_route_id,
            ))
        created += 1
    await session.commit()
    return created


async def seed_price_history(session: AsyncSession, history_days: int, future_days: int = 120,
                             depart_step: int = 4, observe_step: int = 3, max_days_before: int = 120) -> int:
    """
    История наблюдений цен по каждому рейсу расписания (источник ``demo``).

    Для дат вылета за последние ``history_days`` дней (каждая ``depart_step``-я дата)
    и для всех предстоящих дат вылета на ``future_days`` дней вперёд создаются
    наблюдения каждые ``observe_step`` дней в пределах ``max_days_before`` дней
    до вылета — как если бы парсер работал несколько месяцев и ежедневно
    проверял ближайшие даты. У каждого предстоящего вылета поэтому есть свой
    ряд цен, по которому оценивается его уровень цены. Дополнительно создаётся
    «сегодняшний срез»: текущая цена каждого предстоящего вылета.
    """
    flights = await tracked_flights(session)
    base = await airline_base_fares(session)
    today = dt.date.today()
    now = utcnow()
    noon = dt.time(12, 0)
    records = []
    for f in flights:
        if f.aircompany_id not in base:
            continue  # у авиакомпании нет эконом-тарифов
        level = base[f.aircompany_id]
        head = ("demo", f.source_airport_id, f.dest_airport_id, f.carrier, f.flight_number, "Economy")
        offsets = sorted(set(range(-history_days, 1, depart_step)) | set(range(1, future_days + 1)))
        for dep_offset in offsets:
            departure = today + dt.timedelta(days=dep_offset)
            for days_before in range(0, max_days_before + 1, observe_step):
                observed = departure - dt.timedelta(days=days_before)
                if observed >= today:
                    continue  # сегодняшние цены добавляются срезом ниже
                records.append(head + (
                    departure, dt.datetime.combine(observed, noon, tzinfo=dt.timezone.utc), observed, days_before,
                    demo_flight_price(level, f.flight_number, departure, observed), "RUB"))
        for dep_offset in range(0, future_days + 1):
            departure = today + dt.timedelta(days=dep_offset)
            records.append(head + (departure, now, today, dep_offset,
                                   demo_flight_price(level, f.flight_number, departure, today), "RUB"))
    if not records:
        return 0
    conn = await session.connection()
    raw = await conn.get_raw_connection()
    await raw.driver_connection.copy_records_to_table(
        "price_observation", schema_name="flights", records=records,
        columns=["source", "source_airport_id", "dest_airport_id", "carrier_code", "flight_number", "class_type",
                 "departure_date", "observed_at", "observed_on", "days_before", "price", "currency"],
    )
    await session.commit()
    return len(records)


async def regenerate_demo_history(session: AsyncSession, history_days: int = 240) -> int:
    """
    Пересоздаёт демонстрационную историю цен (только источник ``demo``;
    наблюдения, собранные из других источников, сохраняются).
    """
    await session.execute(delete(PriceObservation).where(PriceObservation.source == "demo"))
    last = await session.scalar(select(func.max(Flight.departure_date)))
    future_days = max(0, min(120, (last - dt.date.today()).days)) if last else 0
    return await seed_price_history(session, history_days, future_days)


async def seed_parser_settings(session: AsyncSession) -> None:
    """Настройки парсера по умолчанию: все маршруты расписания, демо-источник."""
    airports = {a.airport_id: a.iata_code for a in (await session.scalars(select(Airport))).all()}
    routes = sorted({(airports[f.source_airport_id], airports[f.dest_airport_id])
                     for f in await tracked_flights(session)})
    cfg = await session.get(ParserSettings, 1)
    if cfg is None:
        cfg = ParserSettings(id=1)
        session.add(cfg)
    cfg.enabled = False
    cfg.interval_minutes = 360
    cfg.depth_days = 90
    cfg.step_days = 3
    cfg.sources = ["demo"]
    cfg.routes = [list(r) for r in routes]
    await session.commit()


async def seed_all(session: AsyncSession, past_days: int = 60, future_days: int = 120, buyers: int = 40,
                   bookings: int = 900, history_days: int = 240, seed: int = 42) -> Dict[str, int]:
    """Полное демонстрационное заполнение пустой БД. Возвращает статистику."""
    if await session.scalar(select(func.count()).select_from(AirCompany)):
        raise RuntimeError("База данных уже содержит данные. Для повторного заполнения выполните init-db --reset")
    rng = random.Random(seed)
    await seed_reference(session)
    stats = {"flights": await seed_flights(session, past_days, future_days)}
    buyer_ids = await seed_buyers(session, rng, buyers)
    stats["buyers"] = len(buyer_ids)
    stats["bookings"] = await seed_bookings(session, rng, buyer_ids, past_days, bookings)
    stats["price_observations"] = (await seed_price_history(session, history_days, future_days)
                                   if history_days else 0)
    await seed_parser_settings(session)
    return stats
