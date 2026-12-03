"""
Ретроспективная проверка (бэктест) алгоритма «Когда лучше купить?».

Проверяется сама процедура и то, что улучшения работают в ожидаемую сторону
на синтетических данных с известной структурой (см. test_price_model.simulate).
"""
import datetime as dt

from app.backtest import VARIANTS, _Acc, backtest_flight, format_report, load_flights, run_backtest, summarize
from app.database import get_sessionmaker
from tests.test_price_model import TODAY, simulate


def run_synthetic():
    observations, _ = simulate(seed=11)
    accs = {code: _Acc() for code, *_ in VARIANTS}
    calibration = []
    departures, decisions = backtest_flight(observations, TODAY, accs, calibration, window_days=90)
    return summarize(accs, calibration, 1, departures, decisions)


def test_backtest_on_synthetic_data():
    result = run_synthetic()
    assert result.departures >= 20 and result.decisions >= 300
    v = {r.code: r for r in result.variants}
    assert list(v) == ["A", "B", "C", "D", "E"]
    for r in result.variants:
        assert r.trips >= 100 and -5 < r.saving_pct < 30 and r.overpay_pct >= 0
        assert 0 <= r.backfired_pct <= r.waited_pct <= 100
        assert set(r.by_start) <= {90, 60, 45, 30, 21, 14, 7}
    # уровень вылета (фильтр Калмана) точнее, чем пересчёт кривой от одной зашумлённой цены
    assert v["D"].forecast_error_pct < v["A"].forecast_error_pct
    # календарь уточняет оценку цены вылета без его собственных наблюдений
    assert v["C"].cold_error_pct < v["B"].cold_error_pct
    # интервалы прогноза есть только у вариантов с моделью уровня; попадание — около 80 %
    assert v["A"].coverage_pct is None and v["C"].coverage_pct is None
    assert 65 <= v["D"].coverage_pct <= 92
    # учёт вероятности делает алгоритм осторожнее: «подождать» — только при уверенном прогнозе
    assert v["E"].waited_pct <= v["D"].waited_pct
    # вероятность снижения согласуется с фактической частотой
    total = sum(b.count for b in result.calibration)
    assert total >= 200
    assert sum(b.count * abs(b.predicted - b.actual) for b in result.calibration) / total < 0.12
    report = format_report(result)
    for code, title, *_ in VARIANTS:
        assert f"{code}  {title}" in report
    assert "Калибровка вероятности" in report


def test_backtest_uses_only_completed_departures():
    """Предстоящие вылеты и вылеты вне окна не проверяются: их итоговая цена ещё неизвестна."""
    observations, _ = simulate(seed=12)
    upcoming = [o for o in observations if o.departure_date >= TODAY]
    accs = {code: _Acc() for code, *_ in VARIANTS}
    assert backtest_flight(upcoming, TODAY, accs, [], window_days=90) == (0, 0)
    old = [o for o in observations if o.departure_date < TODAY - dt.timedelta(days=100)]
    assert backtest_flight(old, TODAY, accs, [], window_days=90) == (0, 0)
    result = summarize(accs, [], 1, 0, 0)
    assert all(r.trips == 0 and r.saving_pct == 0 for r in result.variants) and result.calibration == []


async def test_backtest_on_database(client):
    """Бэктест по наблюдениям из БД (короткая тестовая история — вылеты за последние 30 дней)."""
    async with get_sessionmaker()() as session:
        data = await load_flights(session, flight_numbers=["su1020"])
        assert list(data) == ["SU1020"]
        assert len(await load_flights(session, limit=3)) == 3
    result = run_backtest(data, dt.date.today(), window_days=30)
    assert result.flights == 1 and result.departures >= 5
    assert all(r.trips > 0 for r in result.variants)
    assert "Рейсов: 1" in format_report(result)
