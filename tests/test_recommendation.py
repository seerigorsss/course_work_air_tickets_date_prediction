"""Модуль рекомендаций «когда лучше купить»: проверка на синтетических кривых цен."""
import datetime as dt
import math
from decimal import Decimal

import pytest

from app.parser.demo_pricing import days_curve
from app.schemas.analytics import PricePoint
from app.services.price_model import Uncertainty
from app.services.recommendation import (
    DEFAULT_UNCERTAINTY, RecommendationEngine, days_text, pct_int, pct_text, plural, wait_phrase,
)

ENGINE = RecommendationEngine()
TODAY = dt.date(2026, 6, 1)


def curve(func, step=3, last=120, observations=10):
    """Точки графика по функции цены от числа дней до вылета."""
    points = []
    for d in range(0, last + 1, step):
        price = Decimal(int(round(func(d))))
        points.append(PricePoint(days_before=d, avg_price=price, median_price=price,
                                 min_price=price - 100, max_price=price + 100, observations=observations))
    return points


def typical(d):
    """Типичная кривая: дорого перед вылетом, минимум примерно за 40 дней, дороже при ранней покупке."""
    return 4000 * days_curve(d)


def recommend(points, days_left, **kwargs):
    kwargs.setdefault("bucket", 3)
    kwargs.setdefault("today", TODAY)
    kwargs.setdefault("departure_date", TODAY + dt.timedelta(days=days_left))
    return ENGINE.recommend(points, days_left, **kwargs)


def test_best_window_and_zones():
    rec = recommend(curve(typical), 40)
    assert rec.status == "ok" and rec.implemented
    # окно лежит вокруг минимума кривой и не захватывает дорогие периоды
    assert 25 <= rec.best_days_to < 40 < rec.best_days_from <= 60
    best = [z for z in rec.zones if z.kind == "best"]
    bad = [z for z in rec.zones if z.kind == "bad"]
    assert [(z.days_from, z.days_to) for z in best] == [(rec.best_days_from, rec.best_days_to)]
    assert len(bad) == 1 and bad[0].days_to == 0 and bad[0].days_from < rec.best_days_to
    # календарные даты окна для данного вылета
    departure = TODAY + dt.timedelta(days=40)
    assert rec.best_date_from == departure - dt.timedelta(days=rec.best_days_from)
    assert rec.best_date_to == departure - dt.timedelta(days=rec.best_days_to)


def test_optimal_inside_best_window():
    rec = recommend(curve(typical), 40)
    assert (rec.action, rec.state) == ("buy_now", "optimal")
    assert rec.headline == "Покупайте сейчас — цена оптимальна"
    assert rec.gauge_position <= 33 and rec.wait_days is None
    assert rec.expected_min_price == rec.expected_price_now


def test_wait_when_too_early():
    rec = recommend(curve(typical), 100)
    assert (rec.action, rec.state) == ("wait", "may_drop")
    assert 34 <= rec.gauge_position <= 66
    # ждать — до начала лучшего периода
    assert 100 - rec.wait_days == rec.best_days_from
    assert rec.wait_until == TODAY + dt.timedelta(days=rec.wait_days)
    assert rec.headline == f"Подождите {rec.wait_label}" and rec.wait_label == wait_phrase(rec.wait_days)
    assert rec.expected_saving_pct >= 4 and rec.expected_saving_rub > 0
    assert rec.expected_min_price == rec.expected_price_now - rec.expected_saving_rub
    assert str(rec.best_days_from) in rec.text and "экономия" in rec.text


def test_wait_a_few_days_just_before_window():
    points = curve(typical)
    window = recommend(points, 40)
    rec = recommend(points, window.best_days_from + 9)
    # снижение ещё впереди, но уже скоро: ждать недолго либо цена уже неотличима от оптимальной
    if rec.action == "wait":
        assert rec.wait_days <= 10 and rec.wait_label in ("до завтра", "пару дней", "около недели")
    else:
        assert rec.state == "optimal"


def test_rising_after_best_window():
    rec = recommend(curve(typical), 4)
    assert (rec.action, rec.state) == ("buy_now", "rising")
    assert rec.headline == "Покупайте сейчас — дальше будет дороже"
    assert rec.gauge_position >= 67
    assert rec.expected_change_week_pct > 0 and "к дню вылета" in rec.text
    # чем ближе вылет, тем «краснее» шкала
    assert recommend(curve(typical), 15).gauge_position <= rec.gauge_position


def test_gauge_moves_from_red_to_yellow_to_green_and_back():
    """По мере приближения вылета: жёлтая зона → зелёная → красная."""
    points = curve(typical)
    states = [recommend(points, left).state for left in range(110, -1, -5)]
    order = [s for i, s in enumerate(states) if i == 0 or states[i - 1] != s]
    assert order == ["may_drop", "optimal", "rising"]


def test_departure_day():
    rec = recommend(curve(typical), 0)
    assert rec.status == "ok" and rec.action == "buy_now" and rec.state == "rising"
    assert rec.text.startswith("Лучший период") and "Вылет сегодня" in rec.text
    assert rec.expected_change_week_pct is None


def test_flat_prices_are_always_optimal():
    points = curve(lambda d: 5000)
    for left in (0, 10, 60, 120):
        rec = recommend(points, left)
        assert (rec.action, rec.state) == ("buy_now", "optimal")
    rec = recommend(points, 30)
    assert (rec.best_days_to, rec.best_days_from) == (0, 122)
    assert [z.kind for z in rec.zones] == ["best"]


def test_early_booking_is_cheapest():
    """Цена только растёт к вылету: лучший период — заранее, после него — «будет только расти»."""
    points = curve(lambda d: 9000 - 40 * d)
    early = recommend(points, 115)
    assert (early.action, early.state) == ("buy_now", "optimal")
    late = recommend(points, 30)
    assert (late.action, late.state) == ("buy_now", "rising") and late.best_days_to > 30


def test_last_minute_is_cheapest():
    """Цена снижается к вылету: советуем ждать почти до вылета."""
    points = curve(lambda d: 4000 + 30 * d)
    rec = recommend(points, 60)
    assert (rec.action, rec.state) == ("wait", "may_drop")
    assert rec.best_days_to == 0 and 60 - rec.wait_days <= rec.best_days_from
    assert recommend(points, 1).state == "optimal"


def scaled(points, k):
    return [PricePoint(days_before=p.days_before, avg_price=p.avg_price * k, median_price=p.median_price * k,
                       min_price=p.min_price * k, max_price=p.max_price * k, observations=p.observations)
            for p in points]


def test_scale_invariance():
    """Если все цены вдвое выше, рекомендация та же, а рубли — вдвое больше."""
    points = curve(typical)
    for left in (4, 40, 100):
        base = recommend(points, left)
        doubled = recommend(scaled(points, 2), left)
        assert (doubled.action, doubled.state, doubled.gauge_position) == (base.action, base.state, base.gauge_position)
        assert doubled.expected_saving_pct == base.expected_saving_pct
        assert doubled.drop_probability == base.drop_probability
        assert abs(doubled.expected_price_now - 2 * base.expected_price_now) <= 1


def test_current_price_above_forecast_increases_saving():
    """Текущая цена выше прогноза: ожидаемое снижение больше (кривая — уже прогноз этого вылета)."""
    points = curve(typical)
    base = recommend(points, 100)
    high = recommend(points, 100, current_price=base.expected_price_now * Decimal("1.1"))
    assert high.action == "wait"
    assert high.expected_min_price == base.expected_min_price
    assert high.expected_saving_pct > base.expected_saving_pct + 5
    # цена ниже минимума прогноза — ждать нечего
    low = recommend(points, 100, current_price=base.expected_min_price * Decimal("0.95"))
    assert low.action == "buy_now" and low.state == "optimal"


def test_legacy_mode_scales_saving():
    """Первая версия алгоритма: экономия в процентах — по кривой, рубли — в масштабе текущей цены."""
    points = curve(typical)
    legacy = dict(use_current_price=False, use_probability=False)
    base = recommend(points, 100, **legacy)
    doubled = recommend(points, 100, current_price=base.expected_price_now * 2, **legacy)
    assert doubled.expected_price_now == base.expected_price_now * 2
    assert doubled.expected_saving_pct == base.expected_saving_pct
    assert abs(doubled.expected_saving_rub - base.expected_saving_rub * 2) <= 2
    assert "Вероятность" not in base.text


def test_probability_gates_waiting():
    """
    Небольшое ожидаемое снижение (около 6 %): ждать советуем, только если снижение
    достаточно вероятно. С обычным порогом (50 %) это совпадает с правилом «экономия от 4 %»,
    с более строгим порогом решение зависит от неопределённости прогноза.
    """
    points = curve(lambda d: 5000 + 10 * max(0, d - 20))   # к 20 дням до вылета цена ниже на ~6 %
    vague = Uncertainty(level_var=0.12 ** 2, eta_var=0.01 ** 2, eps_var=0.06 ** 2)
    tight = Uncertainty(level_var=0.005 ** 2, eta_var=0.001 ** 2, eps_var=0.01 ** 2)
    legacy = recommend(points, 50, uncertainty=vague, use_probability=False)
    assert legacy.action == "wait" and 4 <= legacy.expected_saving_pct <= 8
    usual = recommend(points, 50, uncertainty=vague)
    assert usual.action == "wait" and 0.5 <= usual.drop_probability < 0.7
    assert f"хотя бы на 4 %, — {pct_text(usual.drop_probability)}" in usual.text

    strict = RecommendationEngine()
    strict.WAIT_PROBABILITY = 0.9
    careful = strict.recommend(points, 50, bucket=3, today=TODAY, uncertainty=vague)
    assert careful.action == "buy_now" and careful.drop_probability < 0.9
    assert "не гарантировано" in careful.text and pct_text(careful.drop_probability) in careful.text
    sure = strict.recommend(points, 50, bucket=3, today=TODAY, uncertainty=tight)
    assert sure.action == "wait" and sure.drop_probability >= 0.9
    # чем увереннее прогноз снижения, тем ближе указатель к середине шкалы
    assert 36 <= usual.gauge_position < recommend(points, 50, uncertainty=tight).gauge_position <= 64


def test_price_spike_today_is_not_a_reason_to_wait():
    """
    Цена сегодня выше обычной (выброс), а дальше цена только растёт. Без учёта вероятности
    алгоритм ждал бы «до завтра» возврата к обычной цене сегодняшнего дня; с учётом
    вероятности смотрит только на будущие дни и советует покупать.
    """
    points = curve(lambda d: 4000 + 60 * max(0, 12 - d))   # за 12 дней до вылета цена начинает расти
    now = Decimal(4000 * 1.06)
    blind = recommend(points, 12, current_price=now, use_probability=False)
    assert blind.action == "wait" and blind.wait_days == 1
    rec = recommend(points, 12, current_price=now)
    assert rec.action == "buy_now" and rec.drop_probability < 0.5


def test_probabilities_and_week_interval():
    points = curve(typical)
    for left in (2, 10, 40, 70, 110):
        rec = recommend(points, left)
        assert 0 <= rec.drop_probability <= 1 and 0 <= rec.rise_probability <= 1
        assert rec.expected_week_low_pct <= rec.expected_change_week_pct <= rec.expected_week_high_pct
        # интервал на неделю: ±1,28 стандартного отклонения логарифма
        sd = DEFAULT_UNCERTAINTY.log_sd(min(7, left))
        width = math.log((100 + rec.expected_week_high_pct) / (100 + rec.expected_week_low_pct))
        assert width == pytest.approx(2 * 1.2816 * sd, abs=0.01)
    rising = recommend(points, 4)
    assert rising.rise_probability > 0.9 and "вырастет хотя бы на 4 %" in rising.text
    optimal = recommend(points, 40)
    assert optimal.drop_probability < RecommendationEngine.WAIT_PROBABILITY and optimal.drop_probability_day is not None
    assert recommend(points, 0).drop_probability == 0 and recommend(points, 0).drop_probability_day is None


def test_text_percent_matches_interface():
    """Процент экономии в тексте совпадает с тем, что показывает плитка (округление десятых до целого)."""
    def half_up(x):
        return int(math.floor(x + 0.5))

    for k in range(60):
        points = curve(lambda d, k=k: 4000 * days_curve(d) * (1 + 0.003 * k * (d > 50)))
        rec = recommend(points, 100)
        if rec.action == "wait":
            assert f"около {half_up(rec.expected_saving_pct)} %" in rec.text
    assert [pct_int(x) for x in (17.44, 17.46, 17.5, 0.04, -2.5)] == [17, 18, 18, 0, -3]
    assert pct_text(0.0001) == "1 %" and pct_text(0.999) == "99 %" and pct_text(0.6) == "60 %"


def test_insufficient_data_and_departed():
    few = recommend(curve(typical)[:4], 20)
    assert few.status == "insufficient_data" and few.state == "unknown" and few.action is None
    assert few.gauge_position is None and few.zones == []
    sparse = recommend(curve(typical, observations=1)[:20], 20)
    assert sparse.status == "insufficient_data"
    gone = recommend(curve(typical), -3)
    assert gone.status == "departed" and gone.action is None and gone.gauge_position is None
    assert gone.best_days_from > gone.best_days_to and gone.zones


def test_smoothing_hides_single_outlier():
    """Один выброс не должен разбивать лучший период и менять рекомендацию."""
    points = curve(typical)
    clean = recommend(points, 40)
    noisy_points = curve(typical)
    spike = next(p for p in noisy_points if p.days_before == 39)
    spike.avg_price = spike.avg_price * Decimal("1.05")
    noisy = recommend(noisy_points, 40)
    assert (noisy.action, noisy.state) == (clean.action, clean.state)
    assert noisy.best_days_to <= 39 <= noisy.best_days_from
    smoothed = ENGINE.smooth(points)
    assert len(smoothed) == len(points)
    assert abs(smoothed[5] - float(points[4].avg_price + 2 * points[5].avg_price + points[6].avg_price) / 4) < 1e-6


def test_wording_helpers():
    assert [plural(n, "день", "дня", "дней") for n in (1, 2, 5, 11, 21, 22, 25, 111)] == \
        ["день", "дня", "дней", "дней", "день", "дня", "дней", "дней"]
    assert days_text(44) == "44 дня" and days_text(1) == "1 день"
    assert [wait_phrase(n) for n in (1, 2, 3, 7, 14, 21, 30, 60, 90)] == [
        "до завтра", "пару дней", "пару дней", "около недели", "около двух недель", "около трёх недель",
        "около месяца", "около двух месяцев", "около трёх месяцев"]
