"""API поиска рейсов и детальной информации о рейсе."""
import datetime as dt
from typing import List, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_session
from app.models import ClassType
from app.schemas.analytics import PriceAdviceOut
from app.schemas.flight import FlightDetailOut, SearchResponse, SeatMapOut
from app.services import analytics_service, search_service
from app.services.seatmap import build_seat_map

router = APIRouter(prefix="/api/flights", tags=["Рейсы"])


@router.get("/search", response_model=SearchResponse, summary="Поиск рейсов")
async def search(
    origin: str = Query(..., description="Город или IATA-код аэропорта отправления", examples=["Москва"]),
    destination: str = Query(..., description="Город или IATA-код аэропорта назначения", examples=["LED"]),
    date: dt.date = Query(..., description="Дата вылета, ГГГГ-ММ-ДД"),
    passengers: int = Query(1, ge=1, le=9, description="Количество пассажиров"),
    airlines: Optional[List[str]] = Query(None, description="IATA-коды авиакомпаний (фильтр)"),
    class_type: Optional[ClassType] = Query(None, description="Класс обслуживания"),
    max_stops: int = Query(1, ge=0, le=2, description="Максимум пересадок"),
    baggage: Optional[bool] = Query(None, description="Только с багажом (true) / без (false)"),
    refundable: Optional[bool] = Query(None, description="Только возвратные тарифы"),
    sort: str = Query("price", pattern="^(price|departure|duration)$", description="price | departure | duration"),
    session: AsyncSession = Depends(get_session),
) -> SearchResponse:
    """
    Возвращает варианты перелёта (прямые и с пересадками) с ценами,
    расписанием, авиакомпанией, типом ВС и количеством свободных мест.
    """
    codes: List[str] = []
    for item in airlines or []:
        codes.extend(x for x in item.split(",") if x.strip())
    return await search_service.search_flights(
        session, origin, destination, date, passengers, codes, class_type, max_stops, baggage, refundable, sort,
    )


@router.get("/{flight_id}", response_model=FlightDetailOut, summary="Детальная информация о рейсе")
async def flight_details(flight_id: int, session: AsyncSession = Depends(get_session)) -> FlightDetailOut:
    return await search_service.flight_details(session, flight_id)


@router.get("/{flight_id}/seatmap", response_model=SeatMapOut, summary="Схема салона с занятыми местами")
async def seat_map(flight_id: int, session: AsyncSession = Depends(get_session)) -> SeatMapOut:
    flight = await search_service.get_flight(session, flight_id)
    occupied = await search_service.occupied_seats(session, flight_id)
    return build_seat_map(flight_id, flight.aircraft.seatmap, flight.aircraft.total_capacity, occupied)


@router.get("/{flight_id}/price-advice", response_model=PriceAdviceOut, summary="Когда лучше купить билет на рейс")
async def price_advice(
    flight_id: int,
    class_type: ClassType = Query(ClassType.Economy, description="Класс обслуживания"),
    max_days: int = Query(120, ge=7, le=365, description="Горизонт анализа, дней до вылета"),
    bucket: int = Query(3, ge=1, le=30, description="Шаг группировки точек графика, дней"),
    fare_id: Optional[int] = Query(None, description="Выбранный тариф: цены окна приводятся к его цене "
                                                     "(по умолчанию — самый дешёвый тариф класса)"),
    session: AsyncSession = Depends(get_session),
) -> PriceAdviceOut:
    """
    Статистика цен конкретного рейса по дням до вылета и рекомендация:
    лучший период покупки (зона на графике), состояние цены сейчас
    («оптимальна» / «может ещё снизиться» / «будет только расти»),
    действие «купить сейчас» или «подождать» и ожидаемая экономия.
    Если наблюдений по рейсу и маршруту нет — 404 «Нет данных».
    """
    return await analytics_service.flight_price_advice(session, flight_id, class_type, max_days, bucket, fare_id)
