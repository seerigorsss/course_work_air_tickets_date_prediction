"""«Когда лучше купить?» — анализ цен по конкретному рейсу и рекомендация."""
import contextlib
import datetime as dt
import math
from decimal import Decimal

from sqlalchemy import text

from app.database import get_sessionmaker
from app.services.recommendation import RecommendationEngine

TODAY = dt.date.today()
STATES = {"optimal", "may_drop", "rising"}


def day(offset: int) -> str:
    return (TODAY + dt.timedelta(days=offset)).isoformat()


async def segments(client, origin, destination, offset):
    """Прямые рейсы маршрута на дату (сегменты результатов поиска)."""
    r = await client.get("/api/flights/search", params={"origin": origin, "destination": destination,
                                                        "date": day(offset), "max_stops": 0})
    assert r.status_code == 200, r.text
    return [item["segments"][0] for item in r.json()["items"]]


async def flight_id(client, number, origin, destination, offset) -> int:
    found = [s for s in await segments(client, origin, destination, offset) if s["flight_number"] == number]
    assert found, f"рейс {number} на {day(offset)} не найден"
    return found[0]["flight_id"]


async def advice(client, fid, **params):
    return await client.get(f"/api/flights/{fid}/price-advice", params=params)


async def aircraft_id(client, admin, number, origin, destination) -> int:
    """Воздушное судно, выполняющее регулярный рейс (для создания тестовых рейсов)."""
    detail = (await client.get(f"/api/flights/{await flight_id(client, number, origin, destination, 5)}")).json()
    page = (await client.get("/api/admin/aircraft", params={"q": detail["tail_number"]}, headers=admin)).json()
    return page["items"][0]["aircraft_id"]


@contextlib.asynccontextmanager
async def temp_flight(client, admin, number, origin, destination, offset, aircraft):
    """Временный рейс в расписании (удаляется после проверки)."""
    airports = {a["iata_code"]: a["airport_id"] for a in (await client.get("/api/airports")).json()}
    r = await client.post("/api/admin/flights", headers=admin, json={
        "flight_number": number, "departure_date": day(offset), "departure_time": "08:00",
        "arrival_date": day(offset), "arrival_time": "10:00", "source_airport_id": airports[origin],
        "dest_airport_id": airports[destination], "aircraft_id": aircraft})
    assert r.status_code == 201, r.text
    try:
        yield r.json()
    finally:
        await client.delete(f"/api/admin/flights/{r.json()['flight_id']}", headers=admin)


def check_recommendation(data):
    """Согласованность рекомендации: действие, состояние, шкала и текст не противоречат друг другу."""
    rec, left = data["recommendation"], data["flight"]["days_left"]
    assert rec["implemented"] is True and rec["status"] == "ok"
    assert rec["state"] in STATES and rec["state_title"] and rec["headline"] and rec["text"]
    assert rec["best_days_from"] >= rec["best_days_to"] >= 0
    gauge = rec["gauge_position"]
    if rec["action"] == "wait":
        assert rec["state"] == "may_drop" and 34 <= gauge <= 66
        assert 1 <= rec["wait_days"] <= left
        assert rec["wait_until"] == day(rec["wait_days"])
        assert rec["headline"] == f"Подождите {rec['wait_label']}"
        assert rec["expected_saving_pct"] >= 4 and Decimal(str(rec["expected_saving_rub"])) > 0
        assert Decimal(str(rec["expected_min_price"])) < Decimal(str(rec["expected_price_now"]))
    else:
        assert rec["action"] == "buy_now" and rec["wait_days"] is None
        assert rec["headline"].startswith("Покупайте сейчас")
        if rec["state"] == "rising":
            assert gauge >= 67 and left < rec["best_days_to"] and "дороже" in rec["headline"]
        else:
            assert rec["state"] == "optimal" and gauge <= 33 and "оптимальна" in rec["headline"]
    check_probabilities(data)


def check_probabilities(data):
    """Вероятности, интервалы и составляющие прогноза согласованы с рекомендацией и графиком."""
    rec, left = data["recommendation"], data["flight"]["days_left"]
    assert 0 <= rec["drop_probability"] <= 1
    if rec["action"] == "wait":
        # ждать советуем, только если снижение цены достаточно вероятно
        assert rec["drop_probability"] >= RecommendationEngine.WAIT_PROBABILITY and "Вероятность" in rec["text"]
        assert f"около {math.floor(rec['expected_saving_pct'] + 0.5)} %" in rec["text"]
    if left >= 1:
        assert 0 <= rec["rise_probability"] <= 1
        assert rec["expected_week_low_pct"] <= rec["expected_change_week_pct"] <= rec["expected_week_high_pct"]
    fc = data["forecast"]
    assert fc["interval"] == 0.8 and fc["half_life_days"] == 90
    assert fc["level_observations"] == len(fc["observations"])
    assert all(o["days_before"] >= left and o["observed_on"] <= TODAY.isoformat() for o in fc["observations"])
    assert 0.5 <= fc["noise_pct"] <= 15 and 0 < fc["drift_month_pct"] <= 30
    product = 1.0
    for part in fc["calendar"]:
        assert part["kind"] in ("weekday", "month", "holiday") and part["title"]
        assert abs(part["pct"] - (part["factor"] - 1) * 100) <= 0.06
        product *= part["factor"]
    assert abs(product - fc["calendar_factor"]) < 1e-3
    for p in data["points"]:
        if p["days_before"] < left:
            low, mid, high = (Decimal(str(p[k])) for k in ("forecast_low", "forecast_price", "forecast_high"))
            assert low < mid < high
        else:
            assert p["forecast_low"] is None and p["forecast_high"] is None


async def test_advice_for_flight(client):
    fid = await flight_id(client, "SU1020", "SVO", "LED", 10)
    r = await advice(client, fid)
    assert r.status_code == 200, r.text
    data = r.json()
    # статистика — именно по этому рейсу
    assert data["scope"] == "flight" and data["scope_title"] == "Статистика рейса SU1020"
    flight = data["flight"]
    assert flight["flight_id"] == fid and flight["flight_number"] == "SU1020" and flight["days_left"] == 10
    assert (flight["origin"], flight["destination"], flight["airline_code"]) == ("SVO", "LED", "SU")
    assert data["class_type"] == "Economy" and data["currency"] == "RUB" and data["bucket_days"] == 3

    points = data["points"]
    days = [p["days_before"] for p in points]
    assert len(points) >= 6 and days == sorted(set(days)) and all(d % 3 == 0 for d in days)
    for p in points:
        assert Decimal(str(p["min_price"])) <= Decimal(str(p["avg_price"])) <= Decimal(str(p["max_price"]))
        assert Decimal(str(p["smoothed_price"])) > 0 and p["observations"] > 0
    summary = data["summary"]
    assert summary["observations"] == sum(p["observations"] for p in points)
    assert summary["first_observation"] <= summary["last_observation"] == TODAY.isoformat()

    # текущая цена — цена самого дешёвого эконом-тарифа (как в карточке рейса),
    # кривая приведена к ней; рыночная цена — последнее наблюдение по этому вылету
    current = data["current_price"]
    assert current["kind"] == "booking" and data["scaled_to_booking"] is True
    assert current["fare_class"] == "Economy" and current["fare_code"]
    assert current["market_kind"] == "observed" and current["market_observed_on"] == TODAY.isoformat()
    detail = (await client.get(f"/api/flights/{fid}")).json()
    economy = min(Decimal(str(f["total_price_rub"])) for f in detail["fares"] if f["class_type"] == "Economy")
    assert Decimal(str(current["price"])) == economy

    rec = data["recommendation"]
    check_recommendation(data)
    assert Decimal(str(rec["expected_price_now"])) == Decimal(str(current["price"])).quantize(Decimal(1))
    # лучший период покупки: зона на графике и календарные даты для этого вылета
    best = [z for z in rec["zones"] if z["kind"] == "best"]
    assert len(best) == 1
    assert (best[0]["days_from"], best[0]["days_to"]) == (rec["best_days_from"], rec["best_days_to"])
    departure = dt.date.fromisoformat(flight["departure"][:10])
    assert rec["best_date_from"] == (departure - dt.timedelta(days=rec["best_days_from"])).isoformat()
    assert rec["best_date_to"] == (departure - dt.timedelta(days=rec["best_days_to"])).isoformat()
    assert all(z["kind"] in ("best", "bad") and z["days_from"] >= z["days_to"] for z in rec["zones"])


async def test_forecast_uses_own_departure_prices(client):
    """
    Прогноз учитывает цены именно этого вылета: уровень вылета (фильтр Калмана),
    календарь даты вылета и интервал прогноза.
    """
    fid = await flight_id(client, "SU1020", "SVO", "LED", 10)
    data = (await advice(client, fid)).json()
    fc = data["forecast"]
    # по вылету через 10 дней цены наблюдались ежедневно — уровень оценён по ним
    assert fc["level_observations"] >= 20
    assert [o["days_before"] for o in fc["observations"]] == sorted((o["days_before"] for o in fc["observations"]),
                                                                    reverse=True)
    assert fc["observations"][-1]["observed_on"] == TODAY.isoformat()
    assert 0 < fc["departure_level_sd_pct"] < fc["level_spread_pct"] + 1
    assert [c["kind"] for c in fc["calendar"]][:2] == ["weekday", "month"]
    # прогноз на сегодня в масштабе цены тарифа близок к ней (уровень вылета уже учтён)
    current = Decimal(str(data["current_price"]["price"]))
    assert abs(Decimal(str(fc["forecast_now"])) / current - 1) < Decimal("0.15")
    # интервал прогноза расширяется с удалением от сегодняшнего дня (точки — по возрастанию дней до вылета)
    future = [p for p in data["points"] if p["days_before"] < 10]
    widths = [math.log(float(p["forecast_high"]) / float(p["forecast_low"])) for p in future]
    assert len(widths) >= 3 and widths == sorted(widths, reverse=True)
    check_recommendation(data)


async def test_statistics_differ_between_flights(client):
    """У каждого рейса своя статистика, даже на одном маршруте в один день."""
    found = await segments(client, "SVO", "LED", 12)
    assert len({s["flight_number"] for s in found}) >= 2
    curves = {}
    for seg in found:
        data = (await advice(client, seg["flight_id"])).json()
        assert data["scope"] == "flight" and data["flight"]["flight_number"] == seg["flight_number"]
        curves[seg["flight_number"]] = [p["avg_price"] for p in data["points"]]
    assert len({tuple(c) for c in curves.values()}) == len(curves)


async def test_last_days_before_departure_price_only_rises(client):
    for offset in (1, 3):
        data = (await advice(client, await flight_id(client, "SU1020", "SVO", "LED", offset))).json()
        rec = data["recommendation"]
        assert (rec["action"], rec["state"]) == ("buy_now", "rising"), rec
        assert rec["headline"] == "Покупайте сейчас — дальше будет дороже" and rec["gauge_position"] >= 67
        assert any(z["kind"] == "bad" and z["days_to"] == 0 for z in rec["zones"])
        check_recommendation(data)


async def test_recommendations_are_consistent_for_all_flights(client):
    states = set()
    for origin, destination in (("SVO", "LED"), ("VKO", "AER"), ("DME", "OVB"), ("LED", "MMK")):
        for offset in (2, 9, 17, 24):
            found = await segments(client, origin, destination, offset)
            assert found
            for seg in found:
                r = await advice(client, seg["flight_id"])
                assert r.status_code == 200, r.text
                data = r.json()
                assert data["scope"] == "flight" and data["flight"]["days_left"] == offset
                check_recommendation(data)
                states.add(data["recommendation"]["state"])
    assert "rising" in states


async def test_buy_now_inside_best_period(client, admin):
    """Вылет попадает в лучший период покупки: «покупайте сейчас — цена оптимальна», указатель в зелёной зоне."""
    fid = await flight_id(client, "SU1020", "SVO", "LED", 10)
    window = (await advice(client, fid)).json()["recommendation"]
    middle = (window["best_days_from"] + window["best_days_to"]) // 2
    aircraft = await aircraft_id(client, admin, "SU1020", "SVO", "LED")
    async with temp_flight(client, admin, "SU1020", "SVO", "LED", middle, aircraft) as flight:
        data = (await advice(client, flight["flight_id"])).json()
        rec = data["recommendation"]
        assert (rec["action"], rec["state"]) == ("buy_now", "optimal"), rec
        assert rec["headline"] == "Покупайте сейчас — цена оптимальна" and rec["gauge_position"] <= 33
        assert rec["best_days_to"] <= data["flight"]["days_left"] <= rec["best_days_from"]
        check_recommendation(data)


async def test_wait_advice_long_before_departure(client, admin):
    """Задолго до вылета: «подождите», указатель в середине шкалы, оценка текущей цены по статистике."""
    aircraft = await aircraft_id(client, admin, "SU1020", "SVO", "LED")
    async with temp_flight(client, admin, "SU1020", "SVO", "LED", 80, aircraft) as flight:
        r = await advice(client, flight["flight_id"])
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["scope"] == "flight" and data["flight"]["days_left"] == 80
        rec = data["recommendation"]
        assert (rec["action"], rec["state"]) == ("wait", "may_drop"), rec
        check_recommendation(data)
        assert rec["wait_label"] in ("около месяца", "около двух месяцев")
        # ждать нужно до начала лучшего периода покупки
        assert 80 - rec["wait_days"] <= rec["best_days_from"]
        assert rec["best_days_to"] < 80
        # на этот вылет наблюдений ещё нет — рыночная цена оценивается по статистике рейса
        assert data["current_price"]["kind"] == "booking" and data["current_price"]["market_kind"] == "estimated"
        # своих наблюдений нет — уровень вылета типичный, неопределённость — разброс уровней вылетов
        fc = data["forecast"]
        assert fc["level_observations"] == 0 and fc["observations"] == [] and fc["departure_level_pct"] == 0
        assert fc["departure_level_sd_pct"] >= fc["level_spread_pct"]


async def test_scope_falls_back_to_carrier_and_route(client, admin):
    su = await aircraft_id(client, admin, "SU1020", "SVO", "LED")
    dp = await aircraft_id(client, admin, "DP6070", "VKO", "LED")
    # новый рейс той же авиакомпании: своей статистики нет — берётся статистика авиакомпании на маршруте
    async with temp_flight(client, admin, "SU9020", "SVO", "LED", 20, su) as flight:
        data = (await advice(client, flight["flight_id"])).json()
        assert data["scope"] == "carrier" and "Аэрофлот" in data["scope_title"] and "SU9020" in data["scope_title"]
        check_recommendation(data)
    # рейс авиакомпании, которая раньше не летала по маршруту, — статистика всех рейсов маршрута
    async with temp_flight(client, admin, "DP9020", "SVO", "LED", 20, dp) as flight:
        data = (await advice(client, flight["flight_id"])).json()
        assert data["scope"] == "route" and "SVO → LED" in data["scope_title"]
        check_recommendation(data)


async def test_no_data_and_insufficient_data(client, admin):
    su = await aircraft_id(client, admin, "SU1020", "SVO", "LED")
    # по маршруту SVO → ARH наблюдений нет вовсе
    async with temp_flight(client, admin, "SU9021", "SVO", "ARH", 20, su) as flight:
        r = await advice(client, flight["flight_id"])
        assert r.status_code == 404 and r.json()["detail"] == "Нет данных" and r.json()["code"] == "no_data"
        # несколько наблюдений — график есть, но рекомендация не формируется
        async with get_sessionmaker()() as session:
            await session.execute(text("""
                INSERT INTO price_observation (source, source_airport_id, dest_airport_id, carrier_code,
                                               flight_number, departure_date, observed_on, days_before, price)
                SELECT 'test', :src, :dst, 'SU', 'SU9021', CAST(:today AS date) + 20 + 3 * n,
                       CAST(:today AS date) - 1, 21 + 3 * n, 5000 + 100 * n
                  FROM generate_series(0, 2) AS n"""),
                {"src": flight["source_airport_id"], "dst": flight["dest_airport_id"], "today": TODAY})
            await session.commit()
        try:
            r = await advice(client, flight["flight_id"])
            assert r.status_code == 200, r.text
            data = r.json()
            rec = data["recommendation"]
            assert rec["status"] == "insufficient_data" and rec["state"] == "unknown" and rec["action"] is None
            assert rec["gauge_position"] is None and rec["zones"] == [] and "Недостаточно данных" in rec["headline"]
            assert [p["days_before"] for p in data["points"]] == [21, 24, 27]
            # вчерашнее наблюдение по этому вылету — рыночная цена; показывается цена тарифа
            current = data["current_price"]
            assert current["kind"] == "booking" and current["market_kind"] == "observed"
            assert Decimal(str(current["market_price"])) == 5000 and current["market_observed_on"] == day(-1)
        finally:
            async with get_sessionmaker()() as session:
                await session.execute(text("DELETE FROM price_observation WHERE source = 'test'"))
                await session.commit()
    # для бизнес-класса наблюдений нет
    fid = await flight_id(client, "SU1020", "SVO", "LED", 10)
    r = await advice(client, fid, class_type="Business")
    assert r.status_code == 404 and r.json()["detail"] == "Нет данных"


async def test_departed_flight(client):
    async with get_sessionmaker()() as session:
        fid = await session.scalar(text(
            "SELECT flight_id FROM flight WHERE flight_number = 'SU1020' AND departure_date = :d"),
            {"d": TODAY - dt.timedelta(days=2)})
    assert fid
    data = (await advice(client, fid)).json()
    rec = data["recommendation"]
    assert data["flight"]["days_left"] == -2
    assert rec["status"] == "departed" and rec["action"] is None and rec["gauge_position"] is None
    assert rec["best_days_from"] >= rec["best_days_to"] and any(z["kind"] == "best" for z in rec["zones"])


async def test_parameters(client):
    fid = await flight_id(client, "SU1020", "SVO", "LED", 10)
    weekly = (await advice(client, fid, bucket=7, max_days=60)).json()
    assert weekly["bucket_days"] == 7
    assert all(p["days_before"] % 7 == 0 and p["days_before"] <= 60 for p in weekly["points"])
    assert (await advice(client, fid, bucket=0)).status_code == 422
    assert (await advice(client, fid, max_days=1000)).status_code == 422
    assert (await advice(client, fid, class_type="Luxury")).status_code == 422
    # выбранный тариф: цена окна равна цене этого тарифа; чужой тариф — ошибка
    detail = (await client.get(f"/api/flights/{fid}")).json()
    fare = max(detail["fares"], key=lambda f: Decimal(str(f["total_price_rub"])))
    chosen = (await advice(client, fid, fare_id=fare["ticket_rate_id"])).json()
    assert chosen["current_price"]["fare_id"] == fare["ticket_rate_id"]
    assert Decimal(str(chosen["current_price"]["price"])) == Decimal(str(fare["total_price_rub"]))
    assert Decimal(str(chosen["recommendation"]["expected_price_now"])) == Decimal(str(fare["total_price_rub"])).quantize(Decimal(1))
    assert (await advice(client, fid, fare_id=99999999)).status_code == 422
    r = await advice(client, 99999999)
    assert r.status_code == 404 and r.json()["detail"] == "Рейс не найден"


async def test_separate_analytics_section_removed(client):
    """Отдельного раздела «Анализ цен» нет: анализ открывается только кнопкой у рейса."""
    r = await client.get("/analytics")
    assert r.status_code == 307 and r.headers["location"] == "/"
    assert (await client.get("/api/analytics/prices", params={"origin": "SVO", "destination": "LED"})).status_code == 404
    assert (await client.get("/static/js/analytics.js")).status_code == 404
    index = (await client.get("/")).text
    assert "Анализ цен" not in index and "/static/js/advice.js" in index
    assert "/static/js/advice.js" in (await client.get("/flights/1")).text
    script = (await client.get("/static/js/advice.js")).text
    assert "price-advice" in script and "openPriceAdvice" in script
    assert "Когда лучше купить?" in (await client.get("/static/js/search.js")).text
    assert 'id="advice"' in (await client.get("/help")).text
