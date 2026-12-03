"""Публичные справочные данные для форм поиска (списки городов, аэропортов, авиакомпаний)."""
from typing import List, Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_session
from app.models import AirCompany, Airport
from app.schemas.flight import AirlineBrief, AirportBrief

router = APIRouter(prefix="/api", tags=["Справочники (публичные)"])


class CityOut(BaseModel):
    city: str
    country: str
    airports: List[str]


@router.get("/airports", response_model=List[AirportBrief], summary="Аэропорты, поддерживаемые системой")
async def list_airports(q: Optional[str] = Query(None, description="Поиск по городу, названию или коду"),
                        session: AsyncSession = Depends(get_session)):
    airports = (await session.scalars(select(Airport).order_by(Airport.city, Airport.iata_code))).all()
    if q:
        # поиск без учёта регистра в Python — не зависит от локали БД
        key = q.strip().casefold()
        airports = [a for a in airports
                    if key in a.city.casefold() or key in a.name.casefold() or key in a.iata_code.casefold()]
    return airports


@router.get("/cities", response_model=List[CityOut], summary="Города, поддерживаемые системой")
async def list_cities(session: AsyncSession = Depends(get_session)):
    rows = (await session.scalars(select(Airport).order_by(Airport.city, Airport.iata_code))).all()
    cities = {}
    for a in rows:
        cities.setdefault((a.city, a.country), []).append(a.iata_code)
    return [CityOut(city=c, country=k, airports=v) for (c, k), v in cities.items()]


@router.get("/aircompanies", response_model=List[AirlineBrief], summary="Авиакомпании")
async def list_aircompanies(session: AsyncSession = Depends(get_session)):
    return (await session.scalars(select(AirCompany).order_by(AirCompany.name))).all()
