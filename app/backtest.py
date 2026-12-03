"""
Ретроспективная проверка (бэктест) алгоритма «Когда лучше купить?» на истории цен.

Для прошедших вылетов алгоритм «проигрывается» так, как если бы покупатель
открывал окно рекомендации в прошлом. На каждый день наблюдения модель строится
только по данным, известным на этот день (обычная кривая обновляется раз в
неделю, по понедельникам; уровень вылета — по его ценам до этого дня), поэтому
заглядывания в будущее нет.

Покупатель начинает за L дней до вылета (L = 90, 60, 45, 30, 21, 14, 7) и следует
совету: «покупайте» — покупает по цене этого дня, «подождите» — возвращается к
следующему наблюдению цены и снова спрашивает; в последний день покупает в любом случае.

Сравниваются варианты алгоритма — каждое улучшение добавляется к предыдущим (абляция):
  A — первая версия: скользящее среднее без весов, без календаря, решение — по кривой;
  B — + экспоненциальные веса по давности наблюдений (п. 1);
  C — + календарные множители даты вылета (п. 2);
  D — + уровень цены вылета, фильтр Калмана (п. 3);
  E — + вероятность снижения цены при выборе «подождать» (п. 4) — текущая версия.

Метрики:
  * экономия — насколько цена покупки ниже цены в день начала (в среднем, %);
  * доля возможной экономии — сумма экономии / сумма максимально возможной
    (если бы покупатель знал будущее и купил по минимальной цене);
  * переплата относительно минимума — цена покупки / минимальная цена − 1;
  * «ожидание не оправдалось» — доля случаев, когда алгоритм советовал подождать,
    а итоговая цена оказалась выше цены в день начала;
  * ошибка прогноза цены через 6+ дней (средняя абсолютная, %) и попадание
    фактической цены в 80-процентный интервал прогноза;
  * ошибка оценки цены вылета без его собственных наблюдений (только по
    обычной кривой и календарю);
  * калибровка вероятности снижения: предсказанная вероятность и фактическая
    частота того, что цена в день, когда снижение наиболее вероятно, окажется
    хотя бы на 4 % ниже текущей.

Запуск: ``python -m app.cli backtest [--flights N | --all] [--window ДНЕЙ]``.
"""
import datetime as dt
import math
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from app.services.analytics_service import advice_points
from app.services.price_model import ModelConfig, Observation, daily_series, fit_history, forecast_departure
from app.services.recommendation import RecommendationEngine

#: Варианты алгоритма: код, название, состав модели, первая версия (кривая — скользящее среднее).
VARIANTS: Tuple[Tuple[str, str, ModelConfig, bool], ...] = (
    ("A", "Первая версия (скользящее среднее)",
     ModelConfig(recency=False, calendar=False, departure_level=False, probability=False), True),
    ("B", "+ веса по давности (п. 1)", ModelConfig(calendar=False, departure_level=False, probability=False), False),
    ("C", "+ календарь даты вылета (п. 2)", ModelConfig(departure_level=False, probability=False), False),
    ("D", "+ уровень вылета, фильтр Калмана (п. 3)", ModelConfig(probability=False), False),
    ("E", "+ вероятность снижения (п. 4) — текущая", ModelConfig(), False),
)
STARTS = (90, 60, 45, 30, 21, 14, 7)
#: Горизонт проверки прогноза: следующее наблюдение не раньше чем через столько дней.
FORECAST_HORIZON = 6
DROP_LEVEL = 0.04
CALIBRATION_BINS = ((0.0, 0.2), (0.2, 0.4), (0.4, 0.6), (0.6, 0.8), (0.8, 1.01))


@dataclass
class VariantResult:
    code: str
    title: str
    trips: int = 0
    saving_pct: float = 0.0          # средняя экономия относительно покупки в день начала
    captured_pct: float = 0.0        # доля реализованной возможной экономии
    overpay_pct: float = 0.0         # средняя переплата относительно минимальной цены
    waited_pct: float = 0.0          # доля поездок, где алгоритм посоветовал подождать
    backfired_pct: float = 0.0       # доля поездок, где ожидание привело к более высокой цене
    forecast_error_pct: float = 0.0  # средняя абсолютная ошибка прогноза цены через 6+ дней
    cold_error_pct: float = 0.0      # ошибка оценки цены вылета без его собственных наблюдений
    coverage_pct: Optional[float] = None  # попадание в 80-процентный интервал
    by_start: Dict[int, float] = field(default_factory=dict)  # средняя экономия по дню начала


@dataclass
class CalibrationBin:
    low: float
    high: float
    count: int
    predicted: float
    actual: float


@dataclass
class BacktestResult:
    flights: int
    departures: int
    decisions: int
    variants: List[VariantResult]
    calibration: List[CalibrationBin]


@dataclass
class _Acc:
    """Накопители метрик варианта."""
    savings: List[float] = field(default_factory=list)
    potentials: List[float] = field(default_factory=list)
    overpays: List[float] = field(default_factory=list)
    waited: int = 0
    backfired: int = 0
    forecast_errors: List[float] = field(default_factory=list)
    cold_errors: List[float] = field(default_factory=list)
    inside: int = 0
    intervals: int = 0
    by_start: Dict[int, List[float]] = field(default_factory=dict)


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def backtest_flight(observations: Sequence[Observation], today: dt.date, accs: Dict[str, _Acc],
                    calibration: List[Tuple[float, bool]], window_days: int = 90, bucket: int = 3,
                    max_days: int = 120, engine: Optional[RecommendationEngine] = None) -> Tuple[int, int]:
    """
    Бэктест по наблюдениям одного рейса. Метрики добавляются в ``accs``,
    пары (предсказанная вероятность снижения, снижение произошло) — в ``calibration``.
    Возвращает (число вылетов, число точек решения).
    """
    engine = engine or RecommendationEngine()
    by_departure: Dict[Tuple[str, dt.date], List[Observation]] = {}
    for o in observations:
        by_departure.setdefault(o.key, []).append(o)
    fits: Dict[Tuple[bool, bool, dt.date], object] = {}

    def model_for(config: ModelConfig, day: dt.date):
        monday = day - dt.timedelta(days=day.weekday())
        key = (config.recency, config.calendar, monday)
        if key not in fits:
            fits[key] = fit_history(observations, monday, ModelConfig(
                recency=config.recency, calendar=config.calendar, bucket=bucket, max_days=max_days))
        model = fits[key]
        return None if model is None else replace(model, config=replace(model.config, **{
            "departure_level": config.departure_level, "probability": config.probability}))

    departures = decisions = 0
    for (_, departure), own in sorted(by_departure.items(), key=lambda item: item[0][1]):
        if not (today - dt.timedelta(days=window_days) <= departure < today):
            continue
        series = daily_series(own)  # по убыванию дней до вылета
        if len(series) < 10 or series[-1][0] > 3:
            continue
        departures += 1
        actions: Dict[str, Dict[int, str]] = {code: {} for code, *_ in VARIANTS}
        for idx, (left, day, price) in enumerate(series):
            if left < 1 or left > max(STARTS):
                continue
            later = series[idx + 1:]
            decisions += 1
            for code, _, config, legacy in VARIANTS:
                model = model_for(config, day)
                if model is None:
                    continue
                forecast = forecast_departure(model, own, departure, day)
                points = advice_points(model, forecast, left, legacy=legacy)
                if not engine.enough_data(points):
                    continue
                rec = engine.recommend(points, left, departure_date=departure, current_price=Decimal(str(price)),
                                       bucket=bucket, today=day, uncertainty=forecast.uncertainty,
                                       use_current_price=config.departure_level, use_probability=config.probability)
                actions[code][left] = rec.action or "buy_now"
                acc = accs[code]
                # оценка цены без собственных наблюдений: обычная кривая (и календарь)
                typical = engine.price_at(points, left) if legacy else forecast.typical(left)
                acc.cold_errors.append(abs(typical / price - 1))
                # прогноз цены через FORECAST_HORIZON+ дней
                target = next(((t, p) for t, _, p in later if left - t >= FORECAST_HORIZON), None)
                if target is not None:
                    t, actual = target
                    if config.departure_level:
                        predicted = forecast.median(t)
                        low, high = forecast.interval(t)
                        acc.inside += low <= actual <= high
                        acc.intervals += 1
                    else:  # первая версия: кривая, приведённая к текущей цене
                        predicted = price * engine.price_at(points, t) / engine.price_at(points, left)
                    acc.forecast_errors.append(abs(predicted / actual - 1))
                if code == VARIANTS[-1][0] and rec.drop_probability_day is not None:
                    # вероятность относится к дню, когда снижение наиболее вероятно:
                    # сравниваем с фактической ценой ближайшего к нему наблюдения
                    day_t = rec.drop_probability_day
                    t, _, actual = min(later, key=lambda item: abs(item[0] - day_t), default=(None, None, None))
                    if t is not None and abs(t - day_t) <= bucket:
                        calibration.append((rec.drop_probability, actual <= price * (1 - DROP_LEVEL)))

        # покупатель начинает за L дней до вылета и следует советам
        for code, *_ in VARIANTS:
            acc = accs[code]
            for start in STARTS:
                begin = next((i for i, (t, _, _) in enumerate(series) if t <= start), None)
                if begin is None or series[begin][0] < start - 3 or series[begin][0] not in actions[code]:
                    continue
                buy_now = series[begin][2]
                paid_index = len(series) - 1
                for i in range(begin, len(series)):
                    t = series[i][0]
                    if t < 1 or actions[code].get(t, "buy_now") != "wait":
                        paid_index = i
                        break
                paid = series[paid_index][2]
                best = min(p for _, _, p in series[begin:])
                saving = 1 - paid / buy_now
                acc.savings.append(saving)
                acc.potentials.append(1 - best / buy_now)
                acc.overpays.append(paid / best - 1)
                acc.by_start.setdefault(start, []).append(saving)
                if paid_index != begin:
                    acc.waited += 1
                    acc.backfired += paid > buy_now * 1.001
    return departures, decisions


def summarize(accs: Dict[str, _Acc], calibration: List[Tuple[float, bool]], flights: int, departures: int,
              decisions: int) -> BacktestResult:
    variants = []
    for code, title, config, _ in VARIANTS:
        acc = accs[code]
        trips = len(acc.savings)
        potential = sum(acc.potentials)
        variants.append(VariantResult(
            code=code, title=title, trips=trips,
            saving_pct=100 * _mean(acc.savings),
            captured_pct=100 * sum(acc.savings) / potential if potential > 0 else 0.0,
            overpay_pct=100 * _mean(acc.overpays),
            waited_pct=100 * acc.waited / trips if trips else 0.0,
            backfired_pct=100 * acc.backfired / trips if trips else 0.0,
            forecast_error_pct=100 * _mean(acc.forecast_errors),
            cold_error_pct=100 * _mean(acc.cold_errors),
            coverage_pct=100 * acc.inside / acc.intervals if acc.intervals else None,
            by_start={s: 100 * _mean(v) for s, v in sorted(acc.by_start.items(), reverse=True)},
        ))
    bins = []
    for low, high in CALIBRATION_BINS:
        group = [(p, d) for p, d in calibration if low <= p < high]
        if group:
            bins.append(CalibrationBin(low=low, high=min(high, 1.0), count=len(group),
                                       predicted=_mean([p for p, _ in group]),
                                       actual=_mean([1.0 if d else 0.0 for _, d in group])))
    return BacktestResult(flights=flights, departures=departures, decisions=decisions, variants=variants,
                          calibration=bins)


def run_backtest(observations_by_flight: Dict[str, Sequence[Observation]], today: dt.date, window_days: int = 90,
                 progress: Optional[Callable[[str, int, int], None]] = None) -> BacktestResult:
    """Бэктест по нескольким рейсам (наблюдения каждого рейса — отдельная статистика)."""
    accs = {code: _Acc() for code, *_ in VARIANTS}
    calibration: List[Tuple[float, bool]] = []
    departures = decisions = 0
    for n, (number, observations) in enumerate(observations_by_flight.items(), 1):
        d, k = backtest_flight(observations, today, accs, calibration, window_days)
        departures += d
        decisions += k
        if progress:
            progress(number, n, len(observations_by_flight))
    return summarize(accs, calibration, len(observations_by_flight), departures, decisions)


async def load_flights(session, limit: Optional[int] = None, flight_numbers: Optional[Sequence[str]] = None,
                       today: Optional[dt.date] = None) -> Dict[str, List[Observation]]:
    """Наблюдения цен эконом-класса по рейсам расписания (по одному рейсу на маршрут, если задан ``limit``)."""
    from app.parser.demo_market import tracked_flights
    from app.services.analytics_service import load_observations

    today = today or dt.date.today()
    flights = await tracked_flights(session)
    if flight_numbers:
        wanted = {n.upper() for n in flight_numbers}
        flights = [f for f in flights if f.flight_number.upper() in wanted]
    elif limit:
        # разные маршруты — для разнообразия: сначала по одному рейсу на маршрут
        seen, first, rest = set(), [], []
        for f in flights:
            route = (f.source_airport_id, f.dest_airport_id)
            (rest if route in seen else first).append(f)
            seen.add(route)
        flights = (first + rest)[:limit]
    result = {}
    for f in flights:
        params = {"src": f.source_airport_id, "dst": f.dest_airport_id, "class_type": "Economy",
                  "flight_number": f.flight_number, "max_days": 120, "today": today}
        observations = await load_observations(session, "flight", params)
        if observations:
            result[f.flight_number] = observations
    return result


def format_report(result: BacktestResult) -> str:
    """Текстовый отчёт для консоли."""
    lines = [f"Рейсов: {result.flights}, вылетов: {result.departures}, точек решения: {result.decisions}", ""]
    head = f"{'Вариант':<44}{'Экономия':>10}{'Доля':>8}{'Перепл.':>9}{'Ждали':>8}{'Неудачно':>10}" \
           f"{'Ошибка':>9}{'Без набл.':>11}{'Интервал':>10}"
    lines += [head, "-" * len(head)]
    for v in result.variants:
        cover = f"{v.coverage_pct:.0f} %" if v.coverage_pct is not None else "—"
        lines.append(f"{v.code}  {v.title:<41}{v.saving_pct:>8.2f} %{v.captured_pct:>6.0f} %{v.overpay_pct:>7.2f} %"
                     f"{v.waited_pct:>6.0f} %{v.backfired_pct:>8.1f} %{v.forecast_error_pct:>7.2f} %"
                     f"{v.cold_error_pct:>9.2f} %{cover:>10}")
    lines += ["", "Экономия — средняя разница с покупкой в день начала; доля — от максимально возможной экономии;",
              "переплата — относительно минимальной цены до вылета; ждали — доля советов «подождать»;",
              "неудачно — ожидание закончилось более высокой ценой; ошибка — прогноз цены через 6+ дней;",
              "без набл. — оценка цены вылета без его собственных наблюдений; интервал — попадание в 80 %.", ""]
    lines.append("Средняя экономия по дню начала (дней до вылета):")
    starts = sorted({s for v in result.variants for s in v.by_start}, reverse=True)
    lines.append("    " + "".join(f"{s:>8}" for s in starts))
    for v in result.variants:
        lines.append(f"{v.code}   " + "".join(f"{v.by_start.get(s, math.nan):>7.2f}%" for s in starts))
    if result.calibration:
        lines += ["", "Калибровка вероятности снижения цены хотя бы на 4 % (вариант E):",
                  f"{'Предсказано':>14}{'Наблюдений':>12}{'Средняя':>10}{'Факт':>8}"]
        for b in result.calibration:
            lines.append(f"{f'{b.low:.0%}–{b.high:.0%}':>14}{b.count:>12}{b.predicted:>9.0%}{b.actual:>8.0%}")
        lines.append("Факт — доля случаев, когда в день наиболее вероятного снижения цена действительно")
        lines.append("оказалась хотя бы на 4 % ниже цены в день решения.")
    return "\n".join(lines)
