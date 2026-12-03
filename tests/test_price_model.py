"""
Модель цен для «Когда лучше купить?» (анализ временных рядов): проверка на синтетических
данных с заранее известными параметрами.

Данные строятся по той же структуре, что и модель:
    цена = 4000 · K(t) · W(дата вылета) · exp(a(t) + ε),
где K(t) — типичная кривая по числу дней до вылета, W — календарный множитель
(день недели, праздники), a(t) — случайное блуждание уровня цены вылета, ε — шум.
Проверяется, что модель восстанавливает эти составляющие и что её интервалы
и вероятности согласуются с фактическими будущими ценами.
"""
import datetime as dt
import math
import random

import pytest

from app.parser.demo_pricing import days_curve
from app.services.price_model import (
    DEFAULT_EPS_VAR, DEFAULT_ETA_VAR, DEFAULT_LEVEL0_VAR, MIN_PAIRS, Z80, ModelConfig, Observation, Uncertainty, daily_series, fit_history,
    forecast_departure, holiday_kind, normal_cdf, recency_weight, smooth,
)

TODAY = dt.date(2026, 11, 21)
#: Истинные множители дня недели (пт и вс дороже, вт и ср дешевле).
WEEKDAY = {1: 0.95, 2: 0.95, 4: 1.10, 6: 1.08}


def weekday_factor(departure: dt.date) -> float:
    return WEEKDAY.get(departure.weekday(), 1.0)


def simulate(seed=1, eps=0.03, eta=0.005, s0=0.05, n_dep=90, step=4, today=TODAY,
             calendar=weekday_factor, market=None, observe_after_today=False):
    """
    Наблюдения цен рейса XX1 за 120 дней до вылета (раз в 3 дня).

    :param market: множитель цены в зависимости от даты наблюдения (смена ценового режима).
    :param observe_after_today: генерировать и будущие наблюдения (для проверки прогноза).
    :return: (наблюдения, истинные траектории уровня по датам вылета)
    """
    rnd = random.Random(seed)
    observations, truth = [], {}
    for j in range(n_dep):
        departure = today + dt.timedelta(days=-240 + step * j)
        level, path = rnd.gauss(0, s0), {}
        for t in range(120, -1, -1):
            if t < 120:
                level += rnd.gauss(0, eta)
            path[t] = level
        truth[departure] = path
        for t in range(rnd.randrange(3), 121, 3):
            day = departure - dt.timedelta(days=t)
            if day > today and not observe_after_today:
                continue
            price = 4000 * days_curve(t) * calendar(departure) * math.exp(path[t] + rnd.gauss(0, eps))
            if market is not None:
                price *= market(day)
            observations.append(Observation("XX1", departure, t, day, price))
    return observations, truth


@pytest.fixture(scope="module")
def train():
    return simulate(seed=1)


@pytest.fixture(scope="module")
def model(train):
    return fit_history(train[0], TODAY)


# ----------------------------------------------------------------------
#  Вспомогательные функции
# ----------------------------------------------------------------------
def test_helpers():
    assert holiday_kind(dt.date(2026, 12, 31)) == "new_year" == holiday_kind(dt.date(2027, 1, 10))
    assert holiday_kind(dt.date(2026, 12, 20)) == "new_year" and holiday_kind(dt.date(2026, 12, 19)) == ""
    assert holiday_kind(dt.date(2027, 1, 11)) == ""
    assert holiday_kind(dt.date(2027, 3, 8)) == holiday_kind(dt.date(2027, 3, 10)) == "holiday"
    assert holiday_kind(dt.date(2027, 3, 11)) == "" and holiday_kind(dt.date(2027, 5, 7)) == "holiday"
    assert recency_weight(0, 90) == 1.0 and recency_weight(90, 90) == pytest.approx(0.5)
    assert recency_weight(180, 90) == pytest.approx(0.25) and recency_weight(-5, 90) == 1.0
    assert normal_cdf(0) == pytest.approx(0.5) and normal_cdf(Z80) == pytest.approx(0.9, abs=1e-4)
    assert smooth([1.0, 2.0, 3.0]) == pytest.approx([4 / 3, 2.0, 8 / 3])
    assert Uncertainty(0.01, 0.0001, 0.0004).log_sd(10) == pytest.approx(math.sqrt(0.01 + 0.001 + 0.0004))


def test_daily_series_takes_daily_minimum():
    dep = dt.date(2026, 12, 1)
    obs = [Observation("A", dep, 10, dep - dt.timedelta(days=10), 5000),
           Observation("A", dep, 10, dep - dt.timedelta(days=10), 4800),
           Observation("A", dep, 13, dep - dt.timedelta(days=13), 4500)]
    assert daily_series(obs) == [(13, dep - dt.timedelta(days=13), 4500), (10, dep - dt.timedelta(days=10), 4800)]


def test_no_data():
    assert fit_history([], TODAY) is None
    future_only = [Observation("A", TODAY + dt.timedelta(days=30), 20, TODAY + dt.timedelta(days=10), 4000)]
    assert fit_history(future_only, TODAY) is None


# ----------------------------------------------------------------------
#  Восстановление составляющих модели
# ----------------------------------------------------------------------
def test_curve_shape(model):
    """Типичная кривая: минимум примерно за 30–55 дней, перед вылетом дороже на 40 %+."""
    t_min = min(range(0, 121), key=model.base_curve)
    assert 30 <= t_min <= 55
    assert model.base_curve(0) > 1.4 * model.base_curve(t_min)
    assert model.base_curve(120) > model.base_curve(t_min)
    # кривая восстанавливается с точностью до общего множителя
    ratios = [model.base_curve(t) / (4000 * days_curve(t)) for t in range(2, 118, 4)]
    assert max(ratios) / min(ratios) < 1.06
    # между центрами групп — линейная интерполяция сглаженных значений
    c0, c1 = 1, 4
    assert model.base_curve(c0) == pytest.approx(model.smoothed[0])
    assert model.base_curve((c0 + c1) / 2) == pytest.approx((model.smoothed[0] + model.smoothed[1]) / 2)


def test_variance_parameters_recovered(model):
    """Вариограмма: шум ±3 %, дрейф уровня 0,5 %/день, разброс начального уровня 5 %."""
    assert model.pairs >= MIN_PAIRS
    assert 0.024 <= math.sqrt(model.eps_var) <= 0.036
    assert 0.004 <= math.sqrt(model.eta_var) <= 0.0062
    assert 0.03 <= math.sqrt(model.level0_var) <= 0.07


def test_weekday_factors_recovered(model):
    true = [weekday_factor(dt.date(2026, 11, 16) + dt.timedelta(days=d)) for d in range(7)]
    mean = sum(true) / 7
    for d in range(7):
        assert model.weekday[d] == pytest.approx(true[d] / mean, abs=0.035), d
    assert sum(model.weekday) / 7 == pytest.approx(1.0)
    # пятница и воскресенье — самые дорогие дни, вторник и среда — самые дешёвые
    order = sorted(range(7), key=model.weekday.__getitem__)
    assert set(order[:2]) == {1, 2} and set(order[-2:]) == {4, 6}
    # календарный множитель даты вылета — произведение частей
    friday = dt.date(2026, 11, 27)
    parts = model.calendar_parts(friday)
    assert [kind for kind, _, _ in parts][:2] == ["weekday", "month"]
    assert parts[0][1] == "пятница" and parts[1][1] == "ноябрь"
    assert model.calendar_factor(friday) == pytest.approx(math.prod(f for _, _, f in parts))
    assert model.typical(10, friday) == pytest.approx(model.base_curve(10) * model.calendar_factor(friday))


def test_holiday_factor_recovered():
    """Новогодние вылеты дороже на 25 % — модель выделяет это в отдельный множитель."""
    def calendar(departure):
        return 1.25 if holiday_kind(departure) == "new_year" else 1.0

    today = dt.date(2027, 3, 1)
    obs, _ = simulate(seed=3, today=today, n_dep=120, step=3, calendar=calendar)
    fitted = fit_history(obs, today)
    assert fitted.holiday["new_year"] == pytest.approx(1.25, abs=0.06)
    assert fitted.holiday.get("", 1.0) == 1.0
    parts = fitted.calendar_parts(dt.date(2026, 12, 30))
    assert ("holiday", "новогодние праздники") in [(k, t) for k, t, _ in parts]
    # без календаря всё отклонение «размазывается» по кривой, множители равны 1
    plain = fit_history(obs, today, ModelConfig(calendar=False))
    assert plain.weekday == [1.0] * 7 and plain.calendar_factor(dt.date(2026, 12, 30)) == 1.0


def test_recency_follows_regime_change():
    """Последние 45 дней цены на рынке выше на 25 %: с весами по давности модель быстрее это замечает."""
    shift = TODAY - dt.timedelta(days=45)
    obs, _ = simulate(seed=4, market=lambda day: 1.25 if day > shift else 1.0)
    reference = fit_history(simulate(seed=4)[0], TODAY, ModelConfig(calendar=False, recency=False))
    weighted = fit_history(obs, TODAY, ModelConfig(calendar=False, recency=True))
    plain = fit_history(obs, TODAY, ModelConfig(calendar=False, recency=False))

    def ratio(m):
        return sum(m.base_curve(t) / reference.base_curve(t) for t in range(10, 60, 5)) / 10

    assert ratio(plain) < ratio(weighted)
    assert ratio(weighted) - 1 > 1.5 * (ratio(plain) - 1)


# ----------------------------------------------------------------------
#  Уровень цены конкретного вылета (фильтр Калмана)
# ----------------------------------------------------------------------
def own(model, departure, factors, today):
    """Наблюдения вылета: цена = типичная · множитель (без шума)."""
    return [Observation("XX1", departure, t, departure - dt.timedelta(days=t), model.typical(t, departure) * f)
            for t, f in factors.items() if departure - dt.timedelta(days=t) <= today]


def test_persistent_deviation_is_learned(model):
    departure = TODAY + dt.timedelta(days=40)
    obs = own(model, departure, {t: 1.15 for t in range(120, 39, -3)}, TODAY)
    f = forecast_departure(model, obs, departure, TODAY)
    assert f.days_left == 40 and len(f.observations) == len(obs)
    assert f.level_factor == pytest.approx(1.15, abs=0.02)
    assert f.median(20) == pytest.approx(model.typical(20, departure) * f.level_factor)
    # после многих наблюдений неопределённость уровня меньше априорной
    assert f.level_var < model.level0_var


def test_single_spike_is_damped(model):
    departure = TODAY + dt.timedelta(days=40)
    factors = {t: 1.0 for t in range(120, 39, -3)}
    factors[42] = 1.15
    f = forecast_departure(model, own(model, departure, factors, TODAY), departure, TODAY)
    assert 1.0 < f.level_factor < 1.08
    # последнее наблюдение свежее — это текущая цена вылета
    assert f.current_price == pytest.approx(model.typical(42, departure) * 1.15)
    assert f.current_observed_on == departure - dt.timedelta(days=42)


def test_forecast_without_own_observations(model):
    departure = TODAY + dt.timedelta(days=70)
    f = forecast_departure(model, [], departure, TODAY)
    assert f.level == 0.0 and f.current_price is None
    assert f.level_var == pytest.approx(model.level0_var + model.eta_var * (model.horizon - 70))
    lo, hi = f.interval(30)
    assert lo < f.median(30) < hi
    assert f.prob_below(30, f.median(30)) == pytest.approx(0.5)


def test_departure_level_can_be_disabled(model, train):
    departure = TODAY + dt.timedelta(days=40)
    obs = own(model, departure, {t: 1.15 for t in range(120, 39, -3)}, TODAY)
    plain = fit_history(train[0], TODAY, ModelConfig(departure_level=False))
    f = forecast_departure(plain, obs, departure, TODAY)
    assert f.level == 0.0 and f.median(20) == pytest.approx(plain.typical(20, departure))


def test_no_lookahead(model):
    """Наблюдения после «сегодня» и с меньшим числом дней до вылета не используются."""
    departure = TODAY + dt.timedelta(days=40)
    past = own(model, departure, {t: 1.0 for t in range(120, 39, -3)}, TODAY)
    future = [Observation("XX1", departure, t, departure - dt.timedelta(days=t), model.typical(t, departure) * 2)
              for t in range(38, 0, -3)]
    a = forecast_departure(model, past, departure, TODAY)
    b = forecast_departure(model, past + future, departure, TODAY)
    assert (a.level, a.level_var, a.observations) == (b.level, b.level_var, b.observations)


def test_stale_price_is_not_current(model):
    departure = TODAY + dt.timedelta(days=40)
    obs = own(model, departure, {t: 1.0 for t in range(120, 55, -3)}, TODAY)
    f = forecast_departure(model, obs, departure, TODAY)
    assert f.observations and f.current_price is None


# ----------------------------------------------------------------------
#  Интервалы и вероятности на независимых данных
# ----------------------------------------------------------------------
def test_interval_coverage_and_probability_calibration(model):
    """
    Модель обучена на одном наборе вылетов, проверяется на другом (независимом):
    в 80-процентный интервал должно попадать около 80 % будущих цен, а предсказанная
    вероятность снижения цены — совпадать с фактической частотой.
    """
    obs, truth = simulate(seed=2, observe_after_today=True)
    by_dep = {}
    for o in obs:
        by_dep.setdefault(o.departure_date, []).append(o)
    inside = total = 0
    predicted, happened = [], []
    for departure, rows in by_dep.items():
        for left in (60, 30, 14):
            as_of = departure - dt.timedelta(days=left)
            if not (TODAY - dt.timedelta(days=200) <= as_of <= TODAY - dt.timedelta(days=60)):
                continue
            f = forecast_departure(model, rows, departure, as_of)
            later = [o for o in rows if o.days_before < left]
            for o in later:
                if o.days_before >= left - 30:
                    lo, hi = f.interval(o.days_before)
                    inside += lo <= o.price <= hi
                    total += 1
            # «цена хотя бы раз опустится ниже 96 % от прогноза на сегодня за ближайшие 2 недели»
            target = f.median(left) * 0.96
            for o in later:
                if left - 14 <= o.days_before < left:
                    predicted.append(f.prob_below(o.days_before, target))
                    happened.append(o.price <= target)
    assert total > 500
    assert 0.74 <= inside / total <= 0.86
    mean_p, freq = sum(predicted) / len(predicted), sum(happened) / len(happened)
    assert abs(mean_p - freq) < 0.06
    for lo, hi in ((0.0, 0.3), (0.3, 0.7), (0.7, 1.01)):
        group = [h for p, h in zip(predicted, happened) if lo <= p < hi]
        group_p = [p for p in predicted if lo <= p < hi]
        if len(group) >= 30:
            assert abs(sum(group) / len(group) - sum(group_p) / len(group_p)) < 0.15, (lo, hi)


@pytest.mark.parametrize("eta", [0.002, 0.01])
def test_drift_estimate_follows_true_drift(eta):
    """Оценка дрейфа уровня отслеживает истинное значение (в 2 раза меньше/больше базового)."""
    fitted = fit_history(simulate(seed=6, eta=eta)[0], TODAY)
    assert math.sqrt(fitted.eta_var) == pytest.approx(eta, rel=0.3)
    assert math.sqrt(fitted.eps_var) == pytest.approx(0.03, rel=0.1)


def test_few_observations_use_default_variances():
    obs, _ = simulate(seed=7, n_dep=2)
    fitted = fit_history(obs[:20], TODAY)
    assert fitted.pairs < MIN_PAIRS
    assert (fitted.eps_var, fitted.eta_var, fitted.level0_var) == (DEFAULT_EPS_VAR, DEFAULT_ETA_VAR, DEFAULT_LEVEL0_VAR)
