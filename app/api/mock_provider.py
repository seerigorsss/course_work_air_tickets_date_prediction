"""
Встроенный демонстрационный «внешний» источник цен.

Имитирует API агрегатора: по HTTP GET возвращает JSON с ценами на рейсы
заданного маршрута и даты (по одному предложению на каждый рейс из
расписания). С заданной вероятностью (DEMO_PROVIDER_FAILURE_RATE) отвечает
ошибкой 503 — это позволяет проверить журналирование ошибок и повторные
попытки парсера.
"""
import datetime as dt
import random

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.database import get_session
from app.models import AirCompany, Aircraft, Airport, Flight
from app.parser.demo_market import airline_base_fares
from app.parser.demo_pricing import demo_flight_price

router = APIRouter(prefix="/mock-provider", tags=["Демо-источник цен"])


@router.get("/v1/prices", summary="Цены на рейсы маршрута на дату (демо)")
async def prices(
    origin: str = Query(..., min_length=3, max_length=3),
    destination: str = Query(..., min_length=3, max_length=3),
    departure_date: dt.date = Query(...),
    session: AsyncSession = Depends(get_session),
):
    if random.random() < get_settings().demo_provider_failure_rate:
        return JSONResponse(status_code=503, content={"success": False, "error": "Service temporarily unavailable"})
    codes = [origin.upper(), destination.upper()]
    airports = {a.iata_code: a for a in (await session.scalars(select(Airport).where(Airport.iata_code.in_(codes))))}
    if len(airports) != 2:
        return JSONResponse(status_code=200, content={"success": False, "error": "Unknown airport code"})
    today = dt.date.today()
    o, d = airports[codes[0]], airports[codes[1]]
    data = []
    if departure_date >= today:
        rows = (await session.execute(
            select(Flight.flight_number, AirCompany.iata_code, AirCompany.aircompany_id)
            .join(Aircraft, Aircraft.aircraft_id == Flight.aircraft_id)
            .join(AirCompany, AirCompany.aircompany_id == Aircraft.aircompany_id)
            .where(Flight.source_airport_id == o.airport_id, Flight.dest_airport_id == d.airport_id,
                   Flight.departure_date == departure_date)
            .order_by(Flight.departure_time)
        )).all()
        base = await airline_base_fares(session) if rows else {}
        for number, carrier, airline_id in rows:
            if airline_id not in base:
                continue  # у авиакомпании нет эконом-тарифов
            price = demo_flight_price(base[airline_id], number, departure_date, today)
            data.append({"carrier": carrier.strip(), "flight_number": number, "price": float(price),
                         "class": "Economy", "transfers": 0})
    return {"success": True, "currency": "RUB", "origin": o.iata_code, "destination": d.iata_code,
            "departure_date": departure_date.isoformat(), "data": data}
