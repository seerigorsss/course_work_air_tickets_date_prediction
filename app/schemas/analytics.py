"""Схемы анализа цен по рейсу и рекомендации «когда лучше купить»."""
import datetime as dt
from decimal import Decimal
from typing import List, Optional

from pydantic import BaseModel

from app.models.enums import ClassType


class PricePoint(BaseModel):
    """Точка графика: статистика цены за N дней до вылета."""

    days_before: int
    avg_price: Decimal
    median_price: Decimal
    min_price: Decimal
    max_price: Decimal
    observations: int
    #: Обычная цена для даты вылета этого рейса: сглаженная типичная кривая
    #: с календарной поправкой (день недели, месяц, праздники).
    smoothed_price: Optional[Decimal] = None
    #: Прогноз цены этого вылета (медиана): обычная цена × уровень вылета.
    #: По этой кривой строится рекомендация.
    forecast_price: Optional[Decimal] = None
    #: 80-процентный интервал прогноза (только для будущих дней).
    forecast_low: Optional[Decimal] = None
    forecast_high: Optional[Decimal] = None


class PriceZone(BaseModel):
    """Диапазон дней до вылета, выделяемый на графике цветом."""

    days_from: int
    days_to: int
    #: Вид зоны: ``best`` — лучший период покупки, ``bad`` — дорогой период.
    kind: str
    label: Optional[str] = None


class RecommendationOut(BaseModel):
    """Рекомендация: что делать сейчас и когда покупать выгоднее всего."""

    implemented: bool = True
    #: ``ok`` — рекомендация сформирована, ``insufficient_data`` — мало данных,
    #: ``departed`` — рейс уже выполнен.
    status: str
    #: ``buy_now`` — покупать сейчас, ``wait`` — подождать.
    action: Optional[str] = None
    #: Состояние цены: ``optimal`` — оптимальна, ``may_drop`` — может ещё
    #: снизиться, ``rising`` — будет только расти, ``unknown`` — не определено.
    state: str = "unknown"
    state_title: str = ""
    headline: str
    text: str
    #: Сколько дней подождать (для ``wait``) и до какой даты.
    wait_days: Optional[int] = None
    wait_label: Optional[str] = None
    wait_until: Optional[dt.date] = None
    #: Лучший период покупки: за сколько дней до вылета (от большего к меньшему)…
    best_days_from: Optional[int] = None
    best_days_to: Optional[int] = None
    #: …и те же границы календарными датами для данного вылета.
    best_date_from: Optional[dt.date] = None
    best_date_to: Optional[dt.date] = None
    #: Цена сейчас и ожидаемый минимум до вылета (руб.).
    expected_price_now: Optional[Decimal] = None
    expected_min_price: Optional[Decimal] = None
    expected_saving_pct: Optional[float] = None
    expected_saving_rub: Optional[Decimal] = None
    #: Ожидаемое изменение цены за ближайшую неделю (или к вылету), % — медиана
    #: прогноза и границы 80-процентного интервала.
    expected_change_week_pct: Optional[float] = None
    expected_week_low_pct: Optional[float] = None
    expected_week_high_pct: Optional[float] = None
    #: Вероятность того, что цена ещё снизится хотя бы на 4 % (в самый вероятный
    #: для этого день — за ``drop_probability_day`` дней до вылета).
    drop_probability: Optional[float] = None
    drop_probability_day: Optional[int] = None
    #: Вероятность роста цены хотя бы на 4 % за неделю (или к вылету).
    rise_probability: Optional[float] = None
    #: Положение указателя на шкале «зелёный → красный», 0–100:
    #: 0–33 — цена оптимальна, 34–66 — может снизиться, 67–100 — будет расти;
    #: внутри зоны положение зависит от вероятностей снижения и роста.
    gauge_position: Optional[int] = None
    zones: List[PriceZone] = []


class CurrentPrice(BaseModel):
    """Текущая цена билета на этот вылет."""

    price: Decimal
    #: ``booking`` — цена выбранного тарифа в системе (как при бронировании),
    #: ``observed`` — последняя цена из источников, ``estimated`` — оценка по статистике.
    kind: str
    observed_on: Optional[dt.date] = None
    #: Тариф, по которому считается цена ``booking``.
    fare_id: Optional[int] = None
    fare_code: Optional[str] = None
    fare_class: Optional[ClassType] = None
    #: Цена по данным мониторинга на сегодня (до приведения к цене тарифа).
    market_price: Optional[Decimal] = None
    #: ``observed`` / ``estimated`` — откуда взята рыночная цена.
    market_kind: Optional[str] = None
    market_observed_on: Optional[dt.date] = None


class AdviceFlight(BaseModel):
    """Рейс, для которого выполняется анализ."""

    flight_id: int
    flight_number: str
    airline: str
    airline_code: str
    origin: str
    origin_city: str
    destination: str
    destination_city: str
    departure: dt.datetime
    days_left: int


class PriceSummary(BaseModel):
    """Сводные показатели использованной статистики."""

    observations: int
    departure_dates: int
    first_observation: dt.date
    last_observation: dt.date
    avg_price: Decimal
    min_price: Decimal
    max_price: Decimal


class CalendarFactor(BaseModel):
    """Календарная поправка к цене: день недели, месяц или праздничный период."""

    kind: str
    title: str
    factor: float
    #: То же в процентах: +9 — на 9 % дороже обычного.
    pct: float


class OwnObservation(BaseModel):
    """Наблюдение цены этого вылета (по одному на день)."""

    days_before: int
    observed_on: dt.date
    price: Decimal


class ForecastInfo(BaseModel):
    """Составляющие прогноза цены вылета (модель временного ряда)."""

    #: Период полураспада весов по давности наблюдений, дней (п. 1).
    half_life_days: Optional[int] = None
    #: Календарные поправки для даты вылета (п. 2) и их произведение.
    calendar: List[CalendarFactor] = []
    calendar_factor: float = 1.0
    #: Отклонение цены этого вылета от обычной, % (п. 3, фильтр Калмана)…
    departure_level_pct: Optional[float] = None
    #: …и его неопределённость (стандартное отклонение), %.
    departure_level_sd_pct: Optional[float] = None
    #: Медиана прогноза цены на сегодня (может отличаться от фактической цены сейчас).
    forecast_now: Optional[Decimal] = None
    #: Сколько наблюдений этого вылета использовано.
    level_observations: int = 0
    observations: List[OwnObservation] = []
    #: Параметры модели, оценённые по истории (в процентах): шум наблюдения,
    #: изменение уровня цены вылета за месяц, разброс уровней вылетов.
    noise_pct: float
    drift_month_pct: float
    level_spread_pct: float
    #: Уровень доверия интервалов прогноза.
    interval: float = 0.8


class PriceAdviceOut(BaseModel):
    """Анализ цен по рейсу с рекомендацией."""

    flight: AdviceFlight
    class_type: ClassType
    currency: str = "RUB"
    #: Какая статистика использована: ``flight`` — по этому рейсу, ``carrier`` —
    #: по рейсам авиакомпании на маршруте, ``route`` — по всем рейсам маршрута.
    scope: str
    scope_title: str
    #: График и ожидаемые цены приведены к цене тарифа в системе:
    #: форма кривой — по данным мониторинга, уровень — по цене тарифа.
    scaled_to_booking: bool = False
    bucket_days: int
    points: List[PricePoint]
    summary: PriceSummary
    current_price: CurrentPrice
    recommendation: RecommendationOut
    #: Составляющие прогноза (нет, если по рейсу нет данных для модели).
    forecast: Optional[ForecastInfo] = None
