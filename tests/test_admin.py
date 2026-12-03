"""Администрирование: справочники, рейсы, отчёты."""
import datetime as dt

DATE = (dt.date.today() + dt.timedelta(days=12)).isoformat()


async def test_aircompany_crud(client, admin):
    r = await client.post("/api/admin/aircompanies", headers=admin,
                          json={"iata_code": "zz", "name": "Тестовые авиалинии", "country": "Россия"})
    assert r.status_code == 201, r.text
    item = r.json()
    assert item["iata_code"] == "ZZ"
    dup = await client.post("/api/admin/aircompanies", headers=admin,
                            json={"iata_code": "ZZ", "name": "Дубликат", "country": "Россия"})
    assert dup.status_code == 409
    upd = await client.put(f"/api/admin/aircompanies/{item['aircompany_id']}", headers=admin,
                           json={"iata_code": "ZZ", "name": "Новое имя", "country": "Россия",
                                 "website": "https://zz.example.com"})
    assert upd.status_code == 200 and upd.json()["name"] == "Новое имя"
    page = (await client.get("/api/admin/aircompanies", params={"q": "Новое"}, headers=admin)).json()
    assert page["total"] == 1
    assert (await client.delete(f"/api/admin/aircompanies/{item['aircompany_id']}", headers=admin)).status_code == 200
    assert (await client.get(f"/api/admin/aircompanies/{item['aircompany_id']}", headers=admin)).status_code == 404


async def test_delete_with_children_is_blocked(client, admin):
    su = next(a for a in (await client.get("/api/admin/aircompanies", params={"q": "Аэрофлот"},
                                           headers=admin)).json()["items"])
    r = await client.delete(f"/api/admin/aircompanies/{su['aircompany_id']}", headers=admin)
    assert r.status_code == 409 and "связанные" in r.json()["detail"]


async def test_reference_validation(client, admin):
    r = await client.post("/api/admin/airports", headers=admin, json={
        "iata_code": "TST", "name": "Тест", "country": "Россия", "city": "Тест", "latitude": 55, "longitude": 37,
        "timezone": "Mars/Olympus", "terminal_count": 1, "runway_count": 1})
    assert r.status_code == 422 and "часовой пояс" in r.json()["detail"]
    r = await client.post("/api/admin/aircraft", headers=admin, json={
        "tail_number": "RA-X", "model": "X", "manufacturer": "X", "total_capacity": 100, "seatmap": "abc",
        "aircompany_id": 1})
    assert r.status_code == 422
    r = await client.post("/api/admin/ticket-rates", headers=admin, json={
        "aircompany_id": 999999, "rate_code": "X", "class_type": "Economy", "base_price": 100, "currency": "RUB",
        "tax_percent": 10, "hand_baggage_kg": 5, "baggage_allowance_kg": 0})
    assert r.status_code == 422


async def test_flight_management(client, admin):
    airports = {a["iata_code"]: a["airport_id"] for a in (await client.get("/api/airports")).json()}
    aircraft = (await client.get("/api/admin/aircraft", params={"q": "RA-73700"}, headers=admin)).json()["items"][0]
    payload = {"flight_number": "su 7777", "departure_date": DATE, "departure_time": "09:00",
               "arrival_date": DATE, "arrival_time": "15:30", "source_airport_id": airports["SVO"],
               "dest_airport_id": airports["OVB"], "aircraft_id": aircraft["aircraft_id"]}
    r = await client.post("/api/admin/flights", headers=admin, json=payload)
    assert r.status_code == 201, r.text
    flight = r.json()
    assert flight["flight_number"] == "SU7777"
    assert flight["available_seats"] == aircraft["total_capacity"]
    assert flight["duration_minutes"] == 150  # +4 часа разницы поясов учтены
    # дубликат номер+дата
    assert (await client.post("/api/admin/flights", headers=admin, json=payload)).status_code == 409
    # прилёт раньше вылета с учётом часовых поясов
    bad = dict(payload, flight_number="SU7778", arrival_time="12:00")
    r = await client.post("/api/admin/flights", headers=admin, json=bad)
    assert r.status_code == 422 and "позже" in r.json()["detail"]
    other_airline = dict(payload, flight_number="DP7777")
    r = await client.post("/api/admin/flights", headers=admin, json=other_airline)
    assert r.status_code == 422 and "IATA-кода авиакомпании" in r.json()["detail"]
    same = dict(payload, flight_number="SU7779", dest_airport_id=airports["SVO"])
    assert (await client.post("/api/admin/flights", headers=admin, json=same)).status_code == 422
    # изменение расписания
    r = await client.put(f"/api/admin/flights/{flight['flight_id']}", headers=admin,
                         json=dict(payload, departure_time="10:00", arrival_time="16:30"))
    assert r.status_code == 200 and r.json()["departure_time"] == "10:00:00"
    listed = (await client.get("/api/admin/flights", params={"q": "SU7777"}, headers=admin)).json()
    assert listed["total"] == 1
    assert (await client.delete(f"/api/admin/flights/{flight['flight_id']}", headers=admin)).status_code == 200


async def test_reports(client, admin):
    today = dt.date.today()
    params = {"date_from": (today - dt.timedelta(days=30)).isoformat(),
              "date_to": (today + dt.timedelta(days=30)).isoformat()}
    for path in ("sales", "flight-load", "airline-revenue", "routes"):
        r = await client.get(f"/api/admin/reports/{path}", params=params, headers=admin)
        assert r.status_code == 200, (path, r.text)
        report = r.json()
        assert report["columns"] and isinstance(report["rows"], list)
        assert report["rows"], path
    sales = (await client.get("/api/admin/reports/sales", params=dict(params, group="month"), headers=admin)).json()
    assert sales["totals"]["revenue_rub"] > 0
    load = (await client.get("/api/admin/reports/flight-load", params=dict(params, only_booked="true"),
                             headers=admin)).json()
    assert all(r["booked_seats"] > 0 for r in load["rows"])
    r = await client.get("/api/admin/reports/sales", params={"date_from": "2026-12-01", "date_to": "2026-01-01"},
                         headers=admin)
    assert r.status_code == 422
