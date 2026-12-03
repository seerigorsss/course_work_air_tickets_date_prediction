"""Поиск рейсов, фильтрация, сортировка, детальная информация о рейсе."""
import datetime as dt
from decimal import Decimal

DATE = (dt.date.today() + dt.timedelta(days=7)).isoformat()


async def search(client, **params):
    params.setdefault("date", DATE)
    return await client.get("/api/flights/search", params=params)


async def test_search_by_city_sorted_by_price(client):
    r = await search(client, origin="Москва", destination="Санкт-Петербург")
    assert r.status_code == 200
    data = r.json()
    assert data["count"] > 0
    prices = [Decimal(str(i["price_per_passenger_rub"])) for i in data["items"]]
    assert prices == sorted(prices)
    seg = data["items"][0]["segments"][0]
    for key in ("flight_number", "airline", "aircraft", "departure", "arrival", "available_seats", "fare"):
        assert key in seg
    assert seg["origin"]["city"] == "Москва"


async def test_search_by_iata_and_ui_format(client):
    r = await search(client, origin="Москва (SVO)", destination="LED", max_stops=0)
    assert r.status_code == 200
    items = r.json()["items"]
    assert items and all(i["segments"][0]["origin"]["iata_code"] == "SVO" for i in items)
    assert all(i["stops"] == 0 for i in items)


async def test_search_with_transfers(client):
    r = await search(client, origin="LED", destination="VVO", max_stops=1)
    items = r.json()["items"]
    assert items and all(i["stops"] == 1 for i in items)
    for it in items:
        a, b = it["segments"]
        assert a["destination"]["iata_code"] == b["origin"]["iata_code"]
        assert b["departure"] > a["arrival"] or a["destination"]["timezone"] != a["origin"]["timezone"]


async def test_filters(client):
    r = await search(client, origin="Москва", destination="LED", airlines="DP", max_stops=0)
    assert all(i["airlines"] == ["DP"] for i in r.json()["items"])
    r = await search(client, origin="Москва", destination="LED", class_type="Business")
    items = r.json()["items"]
    assert items and all(s["fare"]["class_type"] == "Business" for i in items for s in i["segments"])
    r = await search(client, origin="Москва", destination="LED", baggage="true")
    assert all(s["fare"]["baggage_allowance_kg"] > 0 for i in r.json()["items"] for s in i["segments"])
    r = await search(client, origin="Москва", destination="LED", refundable="true")
    assert all(i["refundable"] for i in r.json()["items"])


async def test_sorting(client):
    r = await search(client, origin="Москва", destination="LED", sort="departure")
    deps = [i["departure"] for i in r.json()["items"]]
    assert deps == sorted(deps)
    r = await search(client, origin="Москва", destination="LED", sort="duration")
    durations = [i["duration_minutes"] for i in r.json()["items"]]
    assert durations == sorted(durations)


async def test_search_input_control(client):
    r = await search(client, origin="Атлантида", destination="LED")
    assert r.status_code == 404 and "не найден" in r.json()["detail"]
    r = await search(client, origin="SVO", destination="LED", date="2020-01-01")
    assert r.status_code == 422 and "прошлом" in r.json()["detail"]
    r = await search(client, origin="SVO", destination="LED", date="31-12-2026")
    assert r.status_code == 422
    r = await search(client, origin="SVO", destination="DME")
    assert r.status_code == 422


async def test_flight_details_and_seatmap(client):
    r = await search(client, origin="SVO", destination="LED", max_stops=0)
    flight_id = r.json()["items"][0]["segments"][0]["flight_id"]
    d = (await client.get(f"/api/flights/{flight_id}")).json()
    assert d["fares"] and d["aircraft"]["model"]
    for fare in d["fares"]:
        expected = (Decimal(str(fare["base_price"])) * (1 + Decimal(str(fare["tax_percent"])) / 100)).quantize(
            Decimal("0.01"))
        assert Decimal(str(fare["total_price"])) == expected
    seatmap = d["seatmap"]
    seats = [s for row in seatmap["rows"] for s in row["seats"] if s]
    assert len(seats) == d["aircraft"]["total_capacity"]
    assert seatmap["available"] == d["available_seats"]
    assert (await client.get("/api/flights/999999")).status_code == 404


async def test_public_dictionaries(client):
    cities = (await client.get("/api/cities")).json()
    moscow = next(c for c in cities if c["city"] == "Москва")
    assert set(moscow["airports"]) == {"SVO", "DME", "VKO"}
    assert len((await client.get("/api/airports", params={"q": "пулково"})).json()) == 1
