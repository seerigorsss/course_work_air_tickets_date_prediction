"""
Статистическая модель цены билета на конкретный вылет — анализ и
прогнозирование временного ряда цены (модуль «Когда лучше купить?»).

Цена вылета j за t дней до вылета представляется произведением

    P_j(t) = C(t) · K(d_j) · exp(a_j(t)) · exp(ε),

где
  C(t)   — типичная кривая цены по дням до вылета. Строится по наблюдениям
           прошлых и текущих вылетов; каждое наблюдение входит с весом
           0,5^(возраст / период полураспада), поэтому свежие данные важнее
           старых и кривая подстраивается под изменение цен (п. 1 —
           экспоненциальное взвешивание). Затем кривая сглаживается
           скользящим средним с весами 1-2-1;
  K(d)   — календарный множитель даты вылета d: день недели × месяц ×
           праздничный период (п. 2). Множители и кривая оцениваются
           совместно мультипликативным разложением (итеративная подгонка);
           при малом числе наблюдений множитель стягивается к 1;
  a_j(t) — отклонение уровня цены этого вылета от типичного (спрос именно
           на этот рейс в эту дату). Модель «локального уровня»: уровень
           меняется как случайное блуждание a(t−1) = a(t) + η, наблюдаемая
           цена — уровень плюс шум ε. Текущий уровень оценивается фильтром
           Калмана по наблюдениям цены этого вылета (п. 3);
  ε      — шум наблюдения.

Дисперсии σ_ε² (шум), σ_η² (блуждание уровня за день) и σ_0² (разброс уровней
вылетов в начале продаж) оцениваются по траекториям прошлых вылетов через
вариограмму остатков y = ln(P / (C·K)): для двух наблюдений одного вылета,
разделённых h днями,
  E[(y_{t−h} − y_t)²] = 2σ_ε² + σ_η²·h,
поэтому прямая, проведённая взвешенным МНК через точки (h, квадрат разности)
для h ≈ 1, 7, 14, 28 дней, даёт 2σ_ε² (свободный член) и σ_η² (наклон).
Ошибка формы типичной кривой одинакова для всех вылетов при одном и том же
числе дней до вылета, поэтому из разностей вычитается их среднее по группе
(тот же интервал дней до вылета и тот же шаг h) — иначе она завышала бы σ_η².

Прогноз цены вылета на день t < L (L — сколько дней до вылета сейчас) —
логнормальное распределение с медианой C(t)·K·e^â и дисперсией логарифма
P_L + σ_η²·(L − t) + σ_ε², где P_L — дисперсия оценки уровня. Отсюда
интервалы прогноза и вероятность снижения цены (п. 4).

Модуль не обращается к БД: на вход — наблюдения, на выход — модель и прогноз,
поэтому проверяется модульными тестами на синтетических рядах с известными
параметрами.
"""
import bisect
import datetime as dt
import math
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

WEEKDAYS = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]
MONTHS = ["январь", "февраль", "март", "апрель", "май", "июнь", "июль", "август", "сентябрь", "октябрь",
          "ноябрь", "декабрь"]
HOLIDAY_TITLES = {"new_year": "новогодние праздники", "holiday": "праздничные дни"}

#: Государственные праздники (месяц, день); праздничный период — ±2 дня.
_PUBLIC_HOLIDAYS = ((2, 23), (3, 8), (5, 1), (5, 9), (6, 12), (11, 4))

#: Квантиль нормального распределения для 80-процентного интервала прогноза.
Z80 = 1.2815515655446004

#: Число итераций совместной подгонки кривой и календарных множителей.
CALENDAR_ITERATIONS = 5
#: Сглаживание календарных множителей к 1: «псевдонаблюдения» с отношением 1.
CALENDAR_SHRINK = 15.0
#: Минимум пар приращений для оценки дисперсий; иначе — значения по умолчанию.
MIN_PAIRS = 40
#: Шаги (дней) пар наблюдений для вариограммы.
VARIOGRAM_LAGS = (1, 7, 14, 28)
#: Дисперсии по умолчанию (в логарифмах): шум 3 %, блуждание 0,4 %/день, разброс уровней 4 %.
DEFAULT_EPS_VAR = 0.03 ** 2
DEFAULT_ETA_VAR = 0.004 ** 2
DEFAULT_LEVEL0_VAR = 0.04 ** 2


def holiday_kind(day: dt.date) -> str:
    """Праздничный период даты вылета: ``new_year``, ``holiday`` или пустая строка."""
    if (day.month == 12 and day.day >= 20) or (day.month == 1 and day.day <= 10):
        return "new_year"
    for month, mday in _PUBLIC_HOLIDAYS:
        if abs((day - dt.date(day.year, month, mday)).days) <= 2:
            return "holiday"
    return ""


def normal_cdf(x: float) -> float:
    return 0.5 * math.erfc(-x / math.sqrt(2.0))


def recency_weight(age_days: float, half_life_days: float) -> float:
    """Вес наблюдения возрастом ``age_days`` дней: 1 сегодня, 0,5 через период полураспада."""
    return 0.5 ** (max(0.0, age_days) / half_life_days)


def smooth(values: Sequence[float]) -> List[float]:
    """Скользящее среднее с весами 1-2-1 (на краях — по имеющимся соседям)."""
    result = []
    for i, value in enumerate(values):
        total, weight = 2 * value, 2
        if i > 0:
            total, weight = total + values[i - 1], weight + 1
        if i + 1 < len(values):
            total, weight = total + values[i + 1], weight + 1
        result.append(total / weight)
    return result


@dataclass(frozen=True)
class Observation:
    """Наблюдение цены: вылет (номер рейса и дата), дни до вылета, дата наблюдения, цена в рублях."""

    flight_number: str
    departure_date: dt.date
    days_before: int
    observed_on: dt.date
    price: float

    @property
    def key(self) -> Tuple[str, dt.date]:
        return self.flight_number, self.departure_date


@dataclass(frozen=True)
class ModelConfig:
    """Состав модели: каждое улучшение можно отключить (для ретроспективного сравнения)."""

    recency: bool = True           # п. 1 — веса по давности наблюдений
    calendar: bool = True          # п. 2 — день недели, месяц, праздники
    departure_level: bool = True   # п. 3 — уровень цены конкретного вылета (фильтр Калмана)
    probability: bool = True       # п. 4 — решение с учётом вероятности снижения
    half_life_days: float = 90.0
    bucket: int = 3
    max_days: int = 120


@dataclass(frozen=True)
class Uncertainty:
    """Неопределённость прогноза (дисперсии логарифма цены)."""

    level_var: float   # дисперсия оценки уровня вылета сейчас
    eta_var: float     # прирост дисперсии уровня за день
    eps_var: float     # шум наблюдения

    def log_sd(self, horizon_days: float) -> float:
        """Стандартное отклонение логарифма цены через ``horizon_days`` дней."""
        return math.sqrt(max(1e-12, self.level_var + self.eta_var * max(0.0, horizon_days) + self.eps_var))


@dataclass
class BucketStats:
    """Статистика наблюдений за интервал дней до вылета (точка графика)."""

    days_before: int
    avg_price: float       # средняя цена (с весами по давности, если они включены)
    median_price: float
    min_price: float
    max_price: float
    observations: int


@dataclass
class HistoryModel:
    """Модель, построенная по истории наблюдений на дату ``as_of``."""

    config: ModelConfig
    as_of: dt.date
    buckets: List[BucketStats]
    curve: List[float]            # типичная кривая без календарного множителя, по интервалам
    smoothed: List[float]         # та же кривая после сглаживания 1-2-1
    weekday: List[float]          # множители дней недели (среднее = 1)
    month: Dict[int, float]       # множители месяцев (среднее по месяцам с данными = 1)
    holiday: Dict[str, float]     # множители праздничных периодов (обычные дни = 1)
    eps_var: float
    eta_var: float
    level0_var: float
    pairs: int                    # число пар наблюдений в вариограмме, по которым оценены дисперсии

    @property
    def bucket(self) -> int:
        return self.config.bucket

    @property
    def horizon(self) -> int:
        return self.config.max_days

    def calendar_factor(self, day: dt.date) -> float:
        if not self.config.calendar:
            return 1.0
        return (self.weekday[day.weekday()] * self.month.get(day.month, 1.0)
                * self.holiday.get(holiday_kind(day), 1.0))

    def calendar_parts(self, day: dt.date) -> List[Tuple[str, str, float]]:
        """Составляющие календарного множителя: (вид, подпись, множитель)."""
        if not self.config.calendar:
            return []
        parts = [("weekday", WEEKDAYS[day.weekday()], self.weekday[day.weekday()])]
        if day.month in self.month:
            parts.append(("month", MONTHS[day.month - 1], self.month[day.month]))
        kind = holiday_kind(day)
        if kind and kind in self.holiday:
            parts.append(("holiday", HOLIDAY_TITLES[kind], self.holiday[kind]))
        return parts

    def base_curve(self, days_before: float) -> float:
        """Сглаженная типичная кривая за ``days_before`` дней (интерполяция по серединам интервалов)."""
        xs = self._centers
        ys = self.smoothed
        if len(ys) == 1:
            value = ys[0]
        elif days_before <= xs[0]:
            # перед первой точкой — линейное продолжение (цена у самого вылета растёт быстро)
            slope = (ys[1] - ys[0]) / (xs[1] - xs[0])
            value = ys[0] + slope * (days_before - xs[0])
        elif days_before >= xs[-1]:
            value = ys[-1]
        else:
            i = bisect.bisect_left(xs, days_before)
            share = (days_before - xs[i - 1]) / (xs[i] - xs[i - 1])
            value = ys[i - 1] + (ys[i] - ys[i - 1]) * share
        return max(value, self._floor)

    def __post_init__(self) -> None:
        self._centers = [b.days_before + (self.config.bucket - 1) / 2 for b in self.buckets]
        self._floor = 0.2 * min(self.smoothed)

    def typical(self, days_before: float, departure_date: dt.date) -> float:
        """Типичная цена для даты вылета ``departure_date`` за ``days_before`` дней до вылета."""
        return self.base_curve(days_before) * self.calendar_factor(departure_date)


def daily_series(observations: Iterable[Observation]) -> List[Tuple[int, dt.date, float]]:
    """Ряд цен одного вылета: (дней до вылета, дата, минимальная цена за день), от ранних дат к поздним."""
    by_day: Dict[dt.date, Tuple[int, float]] = {}
    for o in observations:
        known = by_day.get(o.observed_on)
        if known is None or o.price < known[1]:
            by_day[o.observed_on] = (o.days_before, o.price)
    return [(t, day, price) for day, (t, price) in sorted(by_day.items())]


def _group_factors(keys: Sequence, ratios: Sequence[float], weights: Sequence[float],
                   shrink: float = CALENDAR_SHRINK) -> Dict:
    """Средневзвешенное отношение по группам, стянутое к 1 (``shrink`` псевдонаблюдений)."""
    num: Dict = {}
    den: Dict = {}
    for k, r, w in zip(keys, ratios, weights):
        num[k] = num.get(k, 0.0) + w * r
        den[k] = den.get(k, 0.0) + w
    return {k: (num[k] + shrink) / (den[k] + shrink) for k in num}


def fit_history(observations: Sequence[Observation], as_of: dt.date,
                config: ModelConfig = ModelConfig()) -> Optional[HistoryModel]:
    """
    Строит модель по наблюдениям, известным на дату ``as_of``:
    типичную кривую, календарные множители и дисперсии модели уровня.
    Возвращает ``None``, если наблюдений нет.
    """
    rows = [o for o in observations
            if 0 <= o.days_before <= config.max_days and o.observed_on <= as_of and o.price > 0]
    if not rows:
        return None
    n = len(rows)
    bucket = config.bucket
    weights = [recency_weight((as_of - o.observed_on).days, config.half_life_days) if config.recency else 1.0
               for o in rows]
    starts = sorted({o.days_before // bucket * bucket for o in rows})
    index = {b: i for i, b in enumerate(starts)}
    bi = [index[o.days_before // bucket * bucket] for o in rows]
    prices = [o.price for o in rows]
    wd = [o.departure_date.weekday() for o in rows]
    mo = [o.departure_date.month for o in rows]
    ho = [holiday_kind(o.departure_date) for o in rows]

    weekday = [1.0] * 7
    month = {m: 1.0 for m in set(mo)}
    holiday = {k: 1.0 for k in set(ho)}

    def curve_for(cal: List[float]) -> List[float]:
        num, den = [0.0] * len(starts), [0.0] * len(starts)
        for i in range(n):
            num[bi[i]] += weights[i] * prices[i] / cal[i]
            den[bi[i]] += weights[i]
        return [num[k] / den[k] for k in range(len(starts))]

    cal = [1.0] * n
    curve = curve_for(cal)
    if config.calendar:
        for _ in range(CALENDAR_ITERATIONS):
            # множители дня недели при текущих кривой, месяце и праздниках
            ratios = [prices[i] / (curve[bi[i]] * month[mo[i]] * holiday[ho[i]]) for i in range(n)]
            found = _group_factors(wd, ratios, weights)
            mean = sum(found.values()) / len(found)
            weekday = [found.get(d, mean) / mean for d in range(7)]
            # множители месяцев
            ratios = [prices[i] / (curve[bi[i]] * weekday[wd[i]] * holiday[ho[i]]) for i in range(n)]
            found = _group_factors(mo, ratios, weights)
            mean = sum(found.values()) / len(found)
            month = {m: v / mean for m, v in found.items()}
            # праздничные периоды относительно обычных дней
            ratios = [prices[i] / (curve[bi[i]] * weekday[wd[i]] * month[mo[i]]) for i in range(n)]
            found = _group_factors(ho, ratios, weights)
            ordinary = found.get("", 1.0)
            holiday = {k: v / ordinary for k, v in found.items()}
            cal = [weekday[wd[i]] * month[mo[i]] * holiday[ho[i]] for i in range(n)]
            curve = curve_for(cal)

    stats = []
    groups: Dict[int, List[int]] = {}
    for i in range(n):
        groups.setdefault(bi[i], []).append(i)
    for k, b in enumerate(starts):
        idx = groups[k]
        values = sorted(prices[i] for i in idx)
        total_w = sum(weights[i] for i in idx)
        mid = len(values) // 2
        median = values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2
        stats.append(BucketStats(days_before=b, avg_price=sum(weights[i] * prices[i] for i in idx) / total_w,
                                 median_price=median, min_price=values[0], max_price=values[-1],
                                 observations=len(idx)))

    model = HistoryModel(config=config, as_of=as_of, buckets=stats, curve=curve, smoothed=smooth(curve),
                         weekday=weekday, month=month, holiday=holiday, eps_var=DEFAULT_EPS_VAR,
                         eta_var=DEFAULT_ETA_VAR, level0_var=DEFAULT_LEVEL0_VAR, pairs=0)
    _estimate_variances(model, rows, weights)
    return model


def _estimate_variances(model: HistoryModel, rows: Sequence[Observation], weights: Sequence[float]) -> None:
    """Вариограмма остатков по траекториям вылетов (см. описание модуля)."""
    config = model.config
    by_departure: Dict[Tuple[str, dt.date], List[Observation]] = {}
    for o in rows:
        by_departure.setdefault(o.key, []).append(o)
    s_w0 = s_y0 = 0.0
    pairs = []  # (группа, шаг h, разность остатков, вес)
    for (_, departure), obs in by_departure.items():
        series = daily_series(obs)
        if not series:
            continue
        days = [t for t, _, _ in series]
        resid = [math.log(price / model.typical(t, departure)) for t, _, price in series]
        w_of = [recency_weight((model.as_of - day).days, config.half_life_days) if config.recency else 1.0
                for _, day, _ in series]
        if days[0] >= config.max_days - 2 * config.bucket:
            s_w0 += w_of[0]
            s_y0 += w_of[0] * resid[0] ** 2
        for k in range(len(series) - 1):
            j, used = k + 1, None
            for lag in VARIOGRAM_LAGS:
                while j < len(series) and days[k] - days[j] < lag:
                    j += 1
                if j >= len(series):
                    break
                if j != used:
                    h = days[k] - days[j]
                    pairs.append(((days[j] // config.bucket, h), h, resid[j] - resid[k], w_of[j]))
                    used = j

    # среднее по группе — систематическая ошибка формы кривой
    g_w: Dict[Tuple[int, int], float] = {}
    g_wd: Dict[Tuple[int, int], float] = {}
    g_ww: Dict[Tuple[int, int], float] = {}
    for group, _, d, w in pairs:
        g_w[group] = g_w.get(group, 0.0) + w
        g_wd[group] = g_wd.get(group, 0.0) + w * d
        g_ww[group] = g_ww.get(group, 0.0) + w * w
    points = []  # (h, квадрат разности, вес)
    for group, h, d, w in pairs:
        n_eff = g_w[group] ** 2 / g_ww[group]
        if n_eff >= 2:
            d -= g_wd[group] / g_w[group]
            points.append((h, d * d * n_eff / (n_eff - 1), w))
    model.pairs = len(points)
    if len(points) < MIN_PAIRS:
        return

    # прямая v = a + b·h взвешенным МНК; дисперсия квадрата пропорциональна (a + b·h)²
    a, b = 2 * DEFAULT_EPS_VAR, DEFAULT_ETA_VAR
    for _ in range(3):
        s0 = s1 = s2 = sv = shv = 0.0
        for h, v, w in points:
            w /= (a + b * h) ** 2
            s0 += w
            s1 += w * h
            s2 += w * h * h
            sv += w * v
            shv += w * h * v
        det = s0 * s2 - s1 * s1
        if det <= 0:
            return
        b = (s0 * shv - s1 * sv) / det
        a = (sv - b * s1) / s0
        a, b = max(a, 2 * 0.005 ** 2), max(b, 1e-7)
    model.eps_var = min(a / 2, 0.25 ** 2)
    model.eta_var = min(b, 0.03 ** 2)
    if s_w0 > 0:
        model.level0_var = min(max(s_y0 / s_w0 - model.eps_var, 0.0), 0.3 ** 2)


@dataclass
class DepartureForecast:
    """Прогноз цены конкретного вылета на оставшиеся до вылета дни."""

    model: HistoryModel
    departure_date: dt.date
    today: dt.date
    level: float                                   # оценка уровня â (логарифм отклонения от типичной цены)
    level_var: float                               # дисперсия оценки уровня на сегодня
    observations: List[Tuple[int, dt.date, float]]  # ряд цен этого вылета до сегодняшнего дня
    current_price: Optional[float] = None          # последняя свежая цена этого вылета
    current_observed_on: Optional[dt.date] = None

    @property
    def days_left(self) -> int:
        return (self.departure_date - self.today).days

    @property
    def uncertainty(self) -> Uncertainty:
        return Uncertainty(level_var=self.level_var, eta_var=self.model.eta_var, eps_var=self.model.eps_var)

    @property
    def level_factor(self) -> float:
        return math.exp(self.level)

    def typical(self, days_before: float) -> float:
        return self.model.typical(days_before, self.departure_date)

    def median(self, days_before: float) -> float:
        """Медиана прогноза цены за ``days_before`` дней до вылета."""
        return self.typical(days_before) * self.level_factor

    def log_sd(self, days_before: float) -> float:
        return self.uncertainty.log_sd(max(0, self.days_left) - days_before)

    def interval(self, days_before: float, z: float = Z80) -> Tuple[float, float]:
        """Интервал прогноза (по умолчанию 80-процентный)."""
        mid, sd = self.median(days_before), self.log_sd(days_before)
        return mid * math.exp(-z * sd), mid * math.exp(z * sd)

    def prob_below(self, days_before: float, price: float) -> float:
        """Вероятность того, что цена за ``days_before`` дней до вылета будет не выше ``price``."""
        return normal_cdf((math.log(price) - math.log(self.median(days_before))) / self.log_sd(days_before))


def forecast_departure(model: HistoryModel, observations: Iterable[Observation], departure_date: dt.date,
                       today: dt.date, fresh_days: int = 7) -> DepartureForecast:
    """
    Оценивает уровень цены вылета ``departure_date`` фильтром Калмана по его
    наблюдениям (известным на ``today``) и возвращает прогноз.
    """
    config = model.config
    left = max(0, (departure_date - today).days)
    series = daily_series(o for o in observations if o.observed_on <= today and o.days_before >= left)
    eps, eta, level0 = model.eps_var, model.eta_var, model.level0_var
    start = model.horizon
    m, var, prev = 0.0, level0 + eta * max(0, start - left), None
    if config.departure_level:
        for t, _, price in series:
            var = level0 + eta * max(0, start - t) if prev is None else var + eta * max(0, prev - t)
            gain = var / (var + eps)
            m += gain * (math.log(price / model.typical(t, departure_date)) - m)
            var *= 1 - gain
            prev = t
        if prev is not None:
            var += eta * max(0, prev - left)
    current = current_on = None
    if series and (today - series[-1][1]).days <= fresh_days:
        current, current_on = series[-1][2], series[-1][1]
    return DepartureForecast(model=model, departure_date=departure_date, today=today, level=m, level_var=var,
                             observations=series, current_price=current, current_observed_on=current_on)
