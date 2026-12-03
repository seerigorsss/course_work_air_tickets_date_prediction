"""
Модуль формирования рекомендаций «когда лучше купить билет».

Вход — кривая цены вылета по количеству дней до вылета (точки графика),
число дней, оставшихся до вылета, текущая цена и неопределённость прогноза.
Выход — рекомендация:

  * лучший период покупки (зона на графике);
  * состояние цены сейчас: «оптимальна», «может ещё снизиться» или
    «будет только расти» — и положение указателя на шкале зелёный → красный;
  * действие: покупать сейчас или подождать (сколько и до какой даты),
    ожидаемая экономия или ожидаемое удорожание;
  * вероятность снижения цены, вероятность роста за неделю и интервал
    прогноза цены через неделю.

Алгоритм:
  1. Кривая — прогноз цены этого вылета (см. ``price_model``: типичная кривая
     с весами по давности, календарная поправка, уровень вылета); если прогноз
     не задан — сглаженные средние цены (скользящее среднее 1-2-1).
  2. Находится минимум кривой; лучший период — непрерывный диапазон дней
     вокруг минимума, где цена не выше минимума на 4 %.
  3. Для текущего момента (осталось L дней) сравнивается цена сейчас и
     минимальная цена, которая ещё ожидается до вылета. Для каждого будущего
     дня по логнормальному прогнозу считается вероятность того, что цена
     будет ниже текущей хотя бы на 4 %. Подождать рекомендуется, если
     ожидаемая экономия не меньше 4 % и снижение вероятнее, чем его отсутствие
     (вероятность не меньше 50 %); иначе — покупать сейчас. Порог выбран по
     ретроспективной проверке (app/backtest.py): при 60 % алгоритм заметно реже
     советует подождать и теряет экономию, а частота неудачных ожиданий при 50 %
     и так в 2 раза ниже, чем без учёта вероятности.
  4. Если покупать сейчас и лучший период уже позади — цена «будет только
     расти»; если мы внутри лучшего периода (или цена от него неотличима) —
     цена «оптимальна». Положение указателя внутри зоны шкалы определяется
     вероятностями снижения и роста цены.

Модуль не обращается к БД и не зависит от источника данных, поэтому
проверяется модульными тестами на синтетических кривых.
"""
import datetime as dt
import math
from decimal import Decimal
from typing import List, Optional, Sequence

from app.schemas.analytics import PricePoint, PriceZone, RecommendationOut
from app.services.price_model import (DEFAULT_EPS_VAR, DEFAULT_ETA_VAR, DEFAULT_LEVEL0_VAR, Z80, Uncertainty,
                                      normal_cdf)

#: Неопределённость прогноза, если модель её не передала.
DEFAULT_UNCERTAINTY = Uncertainty(level_var=DEFAULT_LEVEL0_VAR, eta_var=DEFAULT_ETA_VAR, eps_var=DEFAULT_EPS_VAR)

_MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября",
           "ноября", "декабря"]

STATE_TITLES = {
    "optimal": "Цена оптимальна",
    "may_drop": "Цена может ещё снизиться",
    "rising": "Цена будет только расти",
    "unknown": "Недостаточно данных",
}


def plural(n: int, one: str, few: str, many: str) -> str:
    """Склонение существительного после числа: 1 день, 2 дня, 5 дней."""
    n = abs(n)
    if n % 10 == 1 and n % 100 != 11:
        return one
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return few
    return many


def days_text(n: int) -> str:
    return f"{n} {plural(n, 'день', 'дня', 'дней')}"


def left_text(days_left: int) -> str:
    """«До вылета 5 дней» / «Вылет сегодня»."""
    return "Вылет сегодня" if days_left == 0 else f"До вылета {days_text(days_left)}"


def date_text(day: dt.date) -> str:
    """Дата вида «15 декабря»."""
    return f"{day.day} {_MONTHS[day.month - 1]}"


def wait_phrase(days: int) -> str:
    """Понятная формулировка срока ожидания."""
    if days <= 1:
        return "до завтра"
    if days <= 3:
        return "пару дней"
    if days <= 10:
        return "около недели"
    if days <= 17:
        return "около двух недель"
    if days <= 24:
        return "около трёх недель"
    if days <= 45:
        return "около месяца"
    if days <= 75:
        return "около двух месяцев"
    return "около трёх месяцев"


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def _money(value: float) -> Decimal:
    return Decimal(int(round(value)))


def pct_int(value: float) -> int:
    """
    Целое число процентов для текста — так же, как его покажет интерфейс:
    значение округляется до десятых (как в ответе API), затем до целого «от нуля».
    """
    tenths = round(abs(value), 1)
    return int(math.copysign(math.floor(tenths + 0.5), value))


def pct_text(probability: float) -> str:
    """Вероятность в процентах для текста: от 1 до 99 %."""
    return f"{max(1, min(99, int(round(probability * 100))))} %"


class RecommendationEngine:
    """Формирователь рекомендаций по статистике цен рейса."""

    #: Признак того, что алгоритм реализован.
    implemented = True
    #: Цена считается оптимальной, если она не выше минимума более чем на эту долю.
    OPTIMAL_TOLERANCE = 0.04
    #: Минимальная ожидаемая экономия, ради которой стоит ждать.
    WAIT_MIN_SAVING = 0.04
    #: Период считается дорогим, если цена выше минимума более чем на эту долю.
    EXPENSIVE_LEVEL = 0.25
    #: Минимальный объём данных для рекомендации.
    MIN_POINTS = 6
    MIN_OBSERVATIONS = 30
    #: Подождать советуем, только если снижение цены хотя бы на WAIT_MIN_SAVING
    #: ожидается с вероятностью не меньше этой.
    WAIT_PROBABILITY = 0.5
    #: Рост цены, вероятность которого показывается для ближайшей недели.
    RISE_LEVEL = 0.04

    # ------------------------------------------------------------------
    #  Подготовка кривой
    # ------------------------------------------------------------------
    def smooth(self, points: Sequence[PricePoint]) -> List[float]:
        """Сглаженные средние цены (скользящее среднее с весами 1-2-1)."""
        prices = [float(p.avg_price) for p in points]
        result = []
        for i, price in enumerate(prices):
            total, weight = 2 * price, 2
            if i > 0:
                total, weight = total + prices[i - 1], weight + 1
            if i + 1 < len(prices):
                total, weight = total + prices[i + 1], weight + 1
            result.append(total / weight)
        return result

    def enough_data(self, points: Sequence[PricePoint]) -> bool:
        return self.enough(len(points), sum(p.observations for p in points))

    def enough(self, n_points: int, n_observations: int) -> bool:
        return n_points >= self.MIN_POINTS and n_observations >= self.MIN_OBSERVATIONS

    def curve(self, points: Sequence[PricePoint]) -> List[float]:
        """Кривая для рекомендации: прогноз вылета, иначе сглаженные, иначе сглаживаемые средние цены."""
        if points and all(p.forecast_price is not None for p in points):
            return [float(p.forecast_price) for p in points]
        if points and all(p.smoothed_price is not None for p in points):
            return [float(p.smoothed_price) for p in points]
        return self.smooth(points)

    def price_at(self, points: Sequence[PricePoint], days_before: int) -> float:
        """Цена по сглаженной кривой за ``days_before`` дней до вылета."""
        days = [p.days_before for p in points]
        return self._interp(days, self.curve(points), max(days_before, 0))

    @staticmethod
    def _interp(days: Sequence[int], prices: Sequence[float], d: float) -> float:
        """Цена за ``d`` дней до вылета (линейная интерполяция между точками)."""
        if d <= days[0]:
            return prices[0]
        if d >= days[-1]:
            return prices[-1]
        for i in range(1, len(days)):
            if d <= days[i]:
                span = days[i] - days[i - 1]
                share = (d - days[i - 1]) / span if span else 0.0
                return prices[i - 1] + (prices[i] - prices[i - 1]) * share
        return prices[-1]

    # ------------------------------------------------------------------
    #  Рекомендация
    # ------------------------------------------------------------------
    def recommend(
        self,
        points: Sequence[PricePoint],
        days_left: Optional[int],
        departure_date: Optional[dt.date] = None,
        current_price: Optional[Decimal] = None,
        bucket: int = 1,
        today: Optional[dt.date] = None,
        uncertainty: Optional[Uncertainty] = None,
        use_current_price: bool = True,
        use_probability: bool = True,
    ) -> RecommendationOut:
        """
        Формирует рекомендацию.

        :param points: точки графика по возрастанию ``days_before``; кривая — ``forecast_price``
                       (прогноз этого вылета), иначе ``smoothed_price``, иначе сглаженные средние.
        :param days_left: сколько дней осталось до вылета (None/отрицательное — рейс выполнен).
        :param departure_date: дата вылета (для календарных дат в рекомендации).
        :param current_price: текущая цена билета на этот вылет, руб., в масштабе кривой (если известна).
        :param bucket: шаг группировки точек, дней.
        :param uncertainty: неопределённость прогноза (для вероятностей и интервалов).
        :param use_current_price: сравнивать будущие цены с текущей ценой (иначе — со значением кривой
                                  сегодня, как в первой версии алгоритма).
        :param use_probability: учитывать вероятность снижения при выборе «подождать».
        """
        today = today or dt.date.today()
        if not self.enough_data(points):
            return RecommendationOut(
                status="insufficient_data", state="unknown", state_title=STATE_TITLES["unknown"],
                headline="Недостаточно данных для рекомендации",
                text="По этому рейсу пока накоплено слишком мало наблюдений цен, чтобы уверенно "
                     "советовать, когда покупать билет. Рекомендация появится по мере сбора данных.",
            )

        days = [p.days_before for p in points]
        prices = self.curve(points)

        # --- лучший период покупки: окно вокруг минимума кривой ---
        i_min = min(range(len(prices)), key=prices.__getitem__)
        g_min = prices[i_min]
        threshold = g_min * (1 + self.OPTIMAL_TOLERANCE)
        lo = hi = i_min
        while lo > 0 and prices[lo - 1] <= threshold:
            lo -= 1
        while hi + 1 < len(prices) and prices[hi + 1] <= threshold:
            hi += 1
        best_to, best_from = days[lo], days[hi] + bucket - 1

        zones = [PriceZone(days_from=best_from, days_to=best_to, kind="best", label="Лучший период покупки")]
        j = 0
        while j < lo and prices[j] >= g_min * (1 + self.EXPENSIVE_LEVEL):
            j += 1
        if j > 0:
            zones.append(PriceZone(days_from=min(days[j - 1] + bucket - 1, best_to - 1), days_to=days[0],
                                   kind="bad", label="Дорогой период"))

        best_dates = {}
        if departure_date is not None:
            best_dates = {"best_date_from": departure_date - dt.timedelta(days=best_from),
                          "best_date_to": departure_date - dt.timedelta(days=best_to)}
        window = f"за {best_to}–{best_from} {plural(best_from, 'день', 'дня', 'дней')} до вылета"
        common = dict(best_days_from=best_from, best_days_to=best_to, zones=zones, **best_dates)

        if days_left is None or days_left < 0:
            return RecommendationOut(
                status="departed", state="unknown", state_title="Рейс выполнен",
                headline="Рейс уже выполнен",
                text=f"По статистике билеты на этот рейс выгоднее всего покупать {window}.", **common)

        # --- цена сейчас и минимум, который ещё ожидается до вылета ---
        left = days_left
        curve_now = self._interp(days, prices, left)
        price_now = float(current_price) if current_price is not None else curve_now
        now = price_now if use_current_price else curve_now
        future = [i for i in range(len(days)) if days[i] <= left]
        min_future = min([now] + [prices[i] for i in future])
        saving = max(0.0, 1 - min_future / now) if now > 0 else 0.0
        # в первой версии алгоритма рубли пересчитывались из кривой в масштаб текущей цены
        scale = price_now / now if (not use_current_price and now > 0) else 1.0

        # --- вероятности по логнормальному прогнозу ---
        unc = uncertainty or DEFAULT_UNCERTAINTY
        drop_price = now * (1 - self.WAIT_MIN_SAVING)
        drops = [(normal_cdf((math.log(drop_price) - math.log(prices[i])) / unc.log_sd(left - days[i])), days[i])
                 for i in range(len(days)) if days[i] < left and prices[i] > 0]
        p_drop, p_drop_day = max(drops) if drops else (0.0, None)
        week = min(7, left)
        change_week = week_low = week_high = p_rise = None
        if left >= 1 and now > 0:
            f_week = self._interp(days, prices, left - week)
            sd = unc.log_sd(week)
            change_week = (f_week / now - 1) * 100
            week_low = (f_week * math.exp(-Z80 * sd) / now - 1) * 100
            week_high = (f_week * math.exp(Z80 * sd) / now - 1) * 100
            p_rise = 1 - normal_cdf((math.log(now * (1 + self.RISE_LEVEL)) - math.log(f_week)) / sd)
        level = now / g_min - 1 if g_min > 0 else 0.0  # насколько цена сейчас выше минимальной
        when = "через неделю" if left > 7 else "к дню вылета"

        base = dict(
            status="ok", expected_price_now=_money(price_now),
            expected_change_week_pct=round(change_week, 1) if change_week is not None else None,
            expected_week_low_pct=round(week_low, 1) if week_low is not None else None,
            expected_week_high_pct=round(week_high, 1) if week_high is not None else None,
            drop_probability=round(p_drop, 3), drop_probability_day=p_drop_day,
            rise_probability=round(p_rise, 3) if p_rise is not None else None,
            **common)

        # --- вариант 1: подождать ---
        can_wait = saving >= self.WAIT_MIN_SAVING and left >= 1 and bool(future)
        if can_wait and (not use_probability or p_drop >= self.WAIT_PROBABILITY):
            near_min = min_future * (1 + self.OPTIMAL_TOLERANCE)
            target = next(i for i in reversed(future) if prices[i] <= near_min)
            target_day = max(0, min(days[target] + bucket - 1, left - 1))
            wait_days = left - target_day
            wait_until = today + dt.timedelta(days=wait_days)
            label = wait_phrase(wait_days)
            saving_rub = _money((now - min_future) * scale)
            chance = (f" Вероятность, что цена снизится хотя бы на 4 %, — {pct_text(p_drop)}."
                      if use_probability else "")
            gauge = (36 + 28 * _clamp((p_drop - self.WAIT_PROBABILITY) / (0.95 - self.WAIT_PROBABILITY))
                     if use_probability
                     else 36 + 28 * _clamp(saving / 0.20))
            return RecommendationOut(
                action="wait", state="may_drop", state_title=STATE_TITLES["may_drop"],
                headline=f"Подождите {label}",
                text=(f"{left_text(left)} — для этого рейса ещё рано. По прогнозу цена снизится "
                      f"примерно за {days_text(target_day)} до вылета, то есть с {date_text(wait_until)}. "
                      f"Ожидаемая экономия — около {pct_int(saving * 100)} % (≈ {saving_rub} ₽).{chance} "
                      f"Лучший период покупки в целом — {window}."),
                wait_days=wait_days, wait_label=label, wait_until=wait_until,
                expected_min_price=_money(min_future * scale),
                expected_saving_pct=round(saving * 100, 1), expected_saving_rub=saving_rub,
                gauge_position=int(round(gauge)),
                **base)

        # --- вариант 2: покупать сейчас ---
        growth = ""
        if change_week is not None and change_week >= 1:
            growth = f" По прогнозу {when} билет будет стоить примерно на {pct_int(change_week)} % дороже."
        risk = ""
        if use_probability and can_wait:
            risk = (f" Снижение цены возможно (в среднем примерно на {pct_int(saving * 100)} %), но не гарантировано: "
                    f"вероятность снижения хотя бы на 4 % — {pct_text(p_drop)}. Надёжнее купить сейчас.")
        past_window = left < best_to and now > threshold
        if past_window:
            rise = ""
            if use_probability and p_rise is not None and p_rise >= 0.5:
                rise = f" Вероятность, что {when} цена вырастет хотя бы на 4 %, — {pct_text(p_rise)}."
            gauge = (70 + 28 * _clamp(p_rise) if use_probability and p_rise is not None
                     else 70 + 28 * _clamp((level - self.OPTIMAL_TOLERANCE) / 0.45))
            return RecommendationOut(
                action="buy_now", state="rising", state_title=STATE_TITLES["rising"],
                headline="Покупайте сейчас — дальше будет дороже",
                text=(f"Лучший период покупки ({window}) уже прошёл. {left_text(left)}: ждать снижения цены "
                      f"не стоит — ближе к вылету она обычно только растёт.{growth}{rise}{risk}"),
                expected_min_price=_money(price_now),
                gauge_position=int(round(gauge)),
                **base)
        low_chance = ""
        if use_probability and not can_wait and drops:
            low_chance = f" Вероятность заметного снижения (хотя бы на 4 %) — всего {pct_text(p_drop)}."
        gauge = (3 + 27 * _clamp(p_drop / self.WAIT_PROBABILITY) if use_probability
                 else 3 + 27 * _clamp(level / self.OPTIMAL_TOLERANCE))
        return RecommendationOut(
            action="buy_now", state="optimal", state_title=STATE_TITLES["optimal"],
            headline="Покупайте сейчас — цена оптимальна",
            text=(f"{left_text(left)} — это лучший период покупки для этого рейса ({window}). "
                  f"Цена близка к минимальной, существенного снижения ждать не стоит.{low_chance}{growth}{risk}"),
            expected_min_price=_money(price_now),
            gauge_position=int(round(gauge)),
            **base)


#: Экземпляр, используемый приложением.
engine = RecommendationEngine()
