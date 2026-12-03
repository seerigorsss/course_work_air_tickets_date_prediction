import datetime as dt
import math
from decimal import Decimal
from typing import Dict, List, Optional, Sequence, Tuple

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import NoDataError, ValidationFailed
from app.models import ClassType, Flight, TicketRate
from app.schemas.analytics import (AdviceFlight, CalendarFactor, CurrentPrice, ForecastInfo, OwnObservation,
                                   PriceAdviceOut, PricePoint, PriceSummary)
from app.services.common import load_currency_rates, to_rub
from app.services.price_model import (DepartureForecast, HistoryModel, ModelConfig, Observation, fit_history,
                                      forecast_departure)
from app.services.recommendation import engine as recommendation_engine
from app.services.search_service import get_flight

_TWO = Decimal("0.01")

#: Текущей считается цена, наблюдавшаяся не более стольких дней назад.
FRESH_PRICE_DAYS = 7

#: Условия отбора наблюдений для каждого уровня статистики.
_SCOPE_FILTERS = {
    "flight": "AND po.flight_number = :flight_number",
    "carrier": "AND po.carrier_code = :carrier",
    "route": "",
}

_ROWS_SQL = """
    SELECT po.flight_number, po.departure_date, po.days_before, po.observed_on,
           po.price * COALESCE(cr.rate_to_rub, 1) AS price
      FROM price_observation po
      LEFT JOIN currency_rate cr ON cr.currency = po.currency
     WHERE po.source_airport_id = :src
       AND po.dest_airport_id   = :dst
       AND po.class_type = CAST(:class_type AS class_type_enum)
       {scope_filter}
       AND po.days_before BETWEEN 0 AND :max_days
       AND po.observed_on <= :today
"""


def _money(value) -> Decimal:
    return Decimal(str(value)).quantize(_TWO)


def _sql(scope: str):
    return text(_ROWS_SQL.format(scope_filter=_SCOPE_FILTERS[scope]))


def _scope_title(scope: str, flight: Flight) -> str:
    airline = flight.aircraft.aircompany.name
    route = f"{flight.source_airport.iata_code} → {flight.dest_airport.iata_code}"
    if scope == "flight":
        return f"Статистика рейса {flight.flight_number}"
    if scope == "carrier":
        return (f"По рейсу {flight.flight_number} данных пока мало — использована статистика рейсов "
                f"авиакомпании «{airline}» на маршруте {route}")
    return (f"По рейсу {flight.flight_number} данных пока мало — использована статистика всех рейсов "
            f"маршрута {route}")


async def load_observations(session: AsyncSession, scope: str, params: Dict) -> List[Observation]:
    """Наблюдения цен уровня статистики ``scope`` (в рублях)."""
    rows = (await session.execute(_sql(scope), params)).all()
    return [Observation(flight_number=r.flight_number, departure_date=r.departure_date, days_before=r.days_before,
                        observed_on=r.observed_on, price=float(r.price)) for r in rows]


def _enough(observations: Sequence[Observation], bucket: int) -> bool:
    points = len({o.days_before // bucket for o in observations})
    return recommendation_engine.enough(points, len(observations))


async def _choose_scope(session: AsyncSession, params: Dict) -> Tuple[str, List[Observation]]:
    """Первый уровень статистики с достаточным объёмом данных (иначе — самый широкий непустой)."""
    fallback: Optional[Tuple[str, List[Observation]]] = None
    for scope in ("flight", "carrier", "route"):
        observations = await load_observations(session, scope, params)
        if _enough(observations, params["bucket"]):
            return scope, observations
        if observations:
            fallback = (scope, observations)
    if fallback is None:
        raise NoDataError("Нет данных")
    return fallback


async def _booking_fare(session: AsyncSession, flight: Flight, fare_id: Optional[int],
                        class_type: ClassType) -> Optional[Tuple[TicketRate, Decimal]]:
    """
    Тариф, цену которого показывает окно анализа, и его цена в рублях:
    выбранный пользователем (``fare_id``) или самый дешёвый тариф класса.
    """
    fares = (await session.scalars(
        select(TicketRate).where(TicketRate.aircompany_id == flight.aircraft.aircompany_id))).all()
    if not fares:
        return None
    rates = await load_currency_rates(session)
    priced = [(f, to_rub(f.total_price, f.currency, rates)) for f in fares]
    if fare_id is not None:
        chosen = [item for item in priced if item[0].ticket_rate_id == fare_id]
        if not chosen:
            raise ValidationFailed("Тариф не относится к авиакомпании этого рейса")
        return chosen[0]
    same_class = [item for item in priced if item[0].class_type == class_type] or priced
    return min(same_class, key=lambda item: item[1])


def _summary(observations: Sequence[Observation], k: float) -> PriceSummary:
    prices = [o.price for o in observations]
    return PriceSummary(
        observations=len(observations),
        departure_dates=len({o.departure_date for o in observations}),
        first_observation=min(o.observed_on for o in observations),
        last_observation=max(o.observed_on for o in observations),
        avg_price=_money(sum(prices) / len(prices) * k),
        min_price=_money(min(prices) * k),
        max_price=_money(max(prices) * k),
    )


def advice_points(model: HistoryModel, forecast: DepartureForecast, days_left: int, k: float = 1.0,
                  legacy: bool = False) -> List[PricePoint]:
    """
    Точки графика по группам дней до вылета (цены умножаются на ``k``):
    статистика наблюдений, обычная цена для даты вылета, прогноз этого вылета
    и интервал прогноза. ``legacy`` — только статистика, как в первой версии
    алгоритма (кривую строит формирователь рекомендаций скользящим средним).
    """
    points = []
    for stats in model.buckets:
        b = stats.days_before
        point = PricePoint(
            days_before=b, avg_price=_money(stats.avg_price * k), median_price=_money(stats.median_price * k),
            min_price=_money(stats.min_price * k), max_price=_money(stats.max_price * k),
            observations=stats.observations)
        if not legacy:
            point.smoothed_price = _money(forecast.typical(b) * k)
            point.forecast_price = _money(forecast.median(b) * k)
            if b < days_left:
                low, high = forecast.interval(b)
                point.forecast_low, point.forecast_high = _money(low * k), _money(high * k)
        points.append(point)
    return points


async def flight_price_advice(
    session: AsyncSession,
    flight_id: int,
    class_type: ClassType = ClassType.Economy,
    max_days: int = 120,
    bucket: int = 3,
    fare_id: Optional[int] = None,
    config: Optional[ModelConfig] = None,
) -> PriceAdviceOut:
    """
    Статистика и прогноз цены рейса по дням до вылета и рекомендация по покупке.
    Если по рейсу и его маршруту нет наблюдений — ``NoDataError``
    («Нет данных», ТЗ п. 4.2.2).

    :param fare_id: тариф, выбранный пользователем; цена окна совпадает с ценой
                    этого тарифа (по умолчанию — самый дешёвый тариф класса).
    :param config: состав модели (по умолчанию — все улучшения включены).
    """
    if not 1 <= bucket <= 30:
        raise ValidationFailed("Шаг группировки — от 1 до 30 дней")
    if not 7 <= max_days <= 365:
        raise ValidationFailed("Горизонт анализа — от 7 до 365 дней")
    flight = await get_flight(session, flight_id)
    today = dt.date.today()
    days_left = (flight.departure_date - today).days
    # горизонт графика должен включать текущий момент
    max_days = min(365, max(max_days, days_left + bucket))
    base_config = config or ModelConfig()
    config = ModelConfig(recency=base_config.recency, calendar=base_config.calendar,
                         departure_level=base_config.departure_level, probability=base_config.probability,
                         half_life_days=base_config.half_life_days, bucket=bucket, max_days=max_days)

    params = {
        "src": flight.source_airport_id,
        "dst": flight.dest_airport_id,
        "class_type": class_type.value,
        "flight_number": flight.flight_number,
        "carrier": flight.aircraft.aircompany.iata_code.strip(),
        "max_days": max_days,
        "bucket": bucket,
        "today": today,
    }
    scope, observations = await _choose_scope(session, params)
    model = fit_history(observations, today, config)
    own = [o for o in observations
           if o.flight_number == flight.flight_number and o.departure_date == flight.departure_date]
    forecast = forecast_departure(model, own, flight.departure_date, today, FRESH_PRICE_DAYS)

    # рыночная цена сейчас: свежее наблюдение этого вылета или медиана прогноза
    if forecast.current_price is not None and days_left >= 0:
        market = CurrentPrice(price=_money(forecast.current_price), kind="observed",
                              observed_on=forecast.current_observed_on)
    else:
        market = CurrentPrice(price=_money(forecast.median(max(days_left, 0))), kind="estimated")

    # приведение к цене тарифа в системе (для выполненного рейса не требуется)
    booking = await _booking_fare(session, flight, fare_id, class_type) if days_left >= 0 else None
    scaled = booking is not None and market.price > 0
    k = 1.0
    if scaled:
        fare, fare_rub = booking
        k = float(fare_rub) / float(market.price)
        current = CurrentPrice(
            price=fare_rub, kind="booking", fare_id=fare.ticket_rate_id, fare_code=fare.rate_code,
            fare_class=fare.class_type, market_price=market.price, market_kind=market.kind,
            market_observed_on=market.observed_on)
    else:
        current = market

    points = advice_points(model, forecast, days_left, k)
    recommendation = recommendation_engine.recommend(
        points, days_left, departure_date=flight.departure_date,
        current_price=current.price if current.kind != "estimated" else None, bucket=bucket, today=today,
        uncertainty=forecast.uncertainty, use_current_price=config.departure_level,
        use_probability=config.probability,
    )

    info = ForecastInfo(
        half_life_days=int(config.half_life_days) if config.recency else None,
        calendar=[CalendarFactor(kind=kind, title=title, factor=round(f, 4), pct=round((f - 1) * 100, 1))
                  for kind, title, f in model.calendar_parts(flight.departure_date)],
        calendar_factor=round(model.calendar_factor(flight.departure_date), 4),
        departure_level_pct=round((forecast.level_factor - 1) * 100, 1) if config.departure_level else None,
        departure_level_sd_pct=round(math.sqrt(forecast.level_var) * 100, 1) if config.departure_level else None,
        forecast_now=_money(forecast.median(days_left) * k) if days_left >= 0 else None,
        level_observations=len(forecast.observations) if config.departure_level else 0,
        observations=[OwnObservation(days_before=t, observed_on=day, price=_money(price * k))
                      for t, day, price in forecast.observations],
        noise_pct=round(math.sqrt(model.eps_var) * 100, 1),
        drift_month_pct=round(math.sqrt(model.eta_var * 30) * 100, 1),
        level_spread_pct=round(math.sqrt(model.level0_var) * 100, 1),
    )

    return PriceAdviceOut(
        flight=AdviceFlight(
            flight_id=flight.flight_id,
            flight_number=flight.flight_number,
            airline=flight.aircraft.aircompany.name,
            airline_code=flight.aircraft.aircompany.iata_code.strip(),
            origin=flight.source_airport.iata_code,
            origin_city=flight.source_airport.city,
            destination=flight.dest_airport.iata_code,
            destination_city=flight.dest_airport.city,
            departure=flight.departure_local,
            days_left=days_left,
        ),
        class_type=class_type,
        scope=scope,
        scope_title=_scope_title(scope, flight),
        scaled_to_booking=scaled,
        bucket_days=bucket,
        points=points,
        summary=_summary(observations, k),
        current_price=current,
        recommendation=recommendation,
        forecast=info,
    )
