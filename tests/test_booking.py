"""Бронирование, электронные билеты, оплата, отмена и аннулирование."""
import asyncio
import datetime as dt
from decimal import Decimal

from sqlalchemy import text

from app.database import get_sessionmaker
from tests.conftest import register_buyer

DATE = (dt.date.today() + dt.timedelta(days=10)).isoformat()
GOOD_CARD = {"method": "card", "card_number": "4111 1111 1111 1111", "card_holder": "IGOR SIROTKIN",
             "card_expiry": "12/30", "card_cvc": "123"}
_passport_seq = [5000000000]


def passenger(**overrides):
    _passport_seq[0] += 1
    data = {"passport_number": str(_passport_seq[0]), "first_name": "Игорь", "last_name": "Сироткин",
            "date_of_birth": "2003-05-14", "nationality": "RU"}
    data.update(overrides)
    return data


async def pick_flight(client, origin="SVO", destination="LED", rate_code=None):
    """Прямой рейс, тариф (по коду или самый дешёвый) и список свободных мест."""
    r = await client.get("/api/flights/search", params={"origin": origin, "destination": destination,
                                                         "date": DATE, "max_stops": 0})
    flight_id = r.json()["items"][0]["segments"][0]["flight_id"]
    details = (await client.get(f"/api/flights/{flight_id}")).json()
    fares = details["fares"]
    fare = next(f for f in fares if f["rate_code"] == rate_code) if rate_code else min(
        fares, key=lambda f: f["total_price_rub"])
    free = [s["number"] for row in details["seatmap"]["rows"] for s in row["seats"] if s and not s["occupied"]]
    return details, fare, free


async def book(client, headers, details, fare, seats, passengers=None):
    passengers = passengers or [passenger() for _ in seats]
    return await client.post("/api/bookings", headers=headers, json={
        "segments": [{"flight_id": details["flight_id"], "ticket_rate_id": fare["ticket_rate_id"], "seats": seats}],
        "passengers": passengers,
    })


async def test_create_booking_and_tickets(client, buyer):
    details, fare, free = await pick_flight(client)
    r = await book(client, buyer, details, fare, free[:2])
    assert r.status_code == 201, r.text
    b = r.json()
    assert len(b["booking_code"]) == 6 and b["status"] == "pending" and b["can_pay"]
    assert len(b["tickets"]) == 2
    assert len({t["ticket_number"] for t in b["tickets"]}) == 2
    # итоговая стоимость вычислена триггером: база + налог
    expected = (Decimal(str(fare["base_price"])) * (1 + Decimal(str(fare["tax_percent"])) / 100)).quantize(
        Decimal("0.01"))
    assert all(Decimal(str(t["total_price"])) == expected for t in b["tickets"])
    assert b["seconds_to_expire"] > 0
    # счётчики мест рейса обновлены триггером
    after = (await client.get(f"/api/flights/{details['flight_id']}")).json()
    assert after["available_seats"] == details["available_seats"] - 2
    # электронный билет доступен владельцу и недоступен другому покупателю
    number = b["tickets"][0]["ticket_number"]
    assert (await client.get(f"/api/tickets/{number}", headers=buyer)).status_code == 200
    other = await register_buyer(client)
    assert (await client.get(f"/api/tickets/{number}", headers=other)).status_code == 404
    assert (await client.get(f"/api/bookings/{b['booking_code']}", headers=other)).status_code == 404


async def test_seat_and_input_control(client, buyer):
    details, fare, free = await pick_flight(client)
    assert (await book(client, buyer, details, fare, [free[0]])).status_code == 201
    r = await book(client, buyer, details, fare, [free[0]])
    assert r.status_code == 409 and "занято" in r.json()["detail"]
    r = await book(client, buyer, details, fare, ["99Z"])
    assert r.status_code == 422
    r = await book(client, buyer, details, fare, ["150A"])
    assert r.status_code == 422 and "нет в салоне" in r.json()["detail"]
    r = await book(client, buyer, details, fare, [free[5]], [passenger(passport_number="12AB")])
    assert r.status_code == 422 and "паспорт" in r.json()["detail"]
    r = await book(client, buyer, details, fare, [free[5]], [passenger(date_of_birth="2999-01-01")])
    assert r.status_code == 422
    # тариф другой авиакомпании
    other, other_fare, _ = await pick_flight(client, "VKO", "LED")
    if other["airline"]["iata_code"] != details["airline"]["iata_code"]:
        r = await book(client, buyer, details, other_fare, [free[6]])
        assert r.status_code == 422 and "Тариф" in r.json()["detail"]
    # паспорт уже зарегистрирован на другого человека
    p = passenger()
    assert (await book(client, buyer, details, fare, [free[7]], [p])).status_code == 201
    r = await book(client, buyer, details, fare, [free[8]], [dict(p, first_name="Пётр")])
    assert r.status_code == 409


async def test_no_seats(client, buyer, admin):
    """Рейс на ВС вместимостью 2 места: третье бронирование — «Мест нет»."""
    airlines = (await client.get("/api/admin/aircompanies", params={"q": "SU"}, headers=admin)).json()["items"]
    su = next(a for a in airlines if a["iata_code"] == "SU")
    ac = await client.post("/api/admin/aircraft", headers=admin, json={
        "tail_number": "RA-TEST2", "model": "Мини-борт", "manufacturer": "Test", "total_capacity": 2,
        "seatmap": "1-1", "aircompany_id": su["aircompany_id"]})
    assert ac.status_code == 201, ac.text
    airports = {a["iata_code"]: a["airport_id"] for a in (await client.get("/api/airports")).json()}
    fl = await client.post("/api/admin/flights", headers=admin, json={
        "flight_number": "SU9990", "departure_date": DATE, "departure_time": "10:00", "arrival_date": DATE,
        "arrival_time": "11:30", "source_airport_id": airports["SVO"], "dest_airport_id": airports["LED"],
        "aircraft_id": ac.json()["aircraft_id"]})
    assert fl.status_code == 201, fl.text
    details = (await client.get(f"/api/flights/{fl.json()['flight_id']}")).json()
    fare = details["fares"][0]
    assert (await book(client, buyer, details, fare, ["1A", "1B"])).status_code == 201
    r = await book(client, buyer, details, fare, ["1A"])
    assert r.status_code == 409 and r.json()["detail"] == "Мест нет"
    # триггер БД не допускает продажу сверх вместимости даже в обход приложения
    from sqlalchemy.exc import DBAPIError

    from app.services.booking_service import NO_SEATS_SQLSTATE
    from app.services.crud import pg_error_info
    async with get_sessionmaker()() as session:
        try:
            await session.execute(text(
                "INSERT INTO flights.ticket (ticket_number, seat_number, total_price, passenger_id, flight_id, "
                "booking_route_id, ticket_rate_id) SELECT 'X-OVER', '1A', 1, passenger_id, flight_id, "
                "booking_route_id, ticket_rate_id FROM flights.ticket WHERE flight_id = :f LIMIT 1"),
                {"f": details["flight_id"]})
            raise AssertionError("триггер должен был запретить продажу")
        except DBAPIError as exc:
            assert pg_error_info(exc)[0] == NO_SEATS_SQLSTATE
        finally:
            await session.rollback()


async def test_concurrent_booking_same_seat(client):
    """Одновременная продажа одного места двум покупателям: успешна ровно одна."""
    a, b = await register_buyer(client), await register_buyer(client)
    details, fare, free = await pick_flight(client)
    seat = free[-1]
    results = await asyncio.gather(book(client, a, details, fare, [seat]), book(client, b, details, fare, [seat]))
    codes = sorted(r.status_code for r in results)
    assert codes == [201, 409]


async def test_payment_flow(client, buyer):
    details, fare, free = await pick_flight(client)
    code = (await book(client, buyer, details, fare, [free[0]])).json()["booking_code"]
    # отказ банка: бронирование остаётся в ожидании оплаты
    r = await client.post(f"/api/bookings/{code}/pay", headers=buyer,
                          json=dict(GOOD_CARD, card_number="4000000000000002"))
    assert r.status_code == 402 and "ожидает оплаты" in r.json()["detail"]
    b = (await client.get(f"/api/bookings/{code}", headers=buyer)).json()
    assert b["status"] == "pending" and b["payment"]["payment_status"] == "failed" and b["can_pay"]
    # сбой платёжного сервиса
    r = await client.post(f"/api/bookings/{code}/pay", headers=buyer,
                          json=dict(GOOD_CARD, card_number="4000000000000069"))
    assert r.status_code == 503
    # некорректные реквизиты
    r = await client.post(f"/api/bookings/{code}/pay", headers=buyer, json=dict(GOOD_CARD, card_number="1234"))
    assert r.status_code == 422
    # повторная попытка — успешно
    r = await client.post(f"/api/bookings/{code}/pay", headers=buyer, json=GOOD_CARD)
    assert r.status_code == 200, r.text
    assert r.json()["payment_status"] == "success" and r.json()["currency"] == "RUB"
    b = (await client.get(f"/api/bookings/{code}", headers=buyer)).json()
    assert b["status"] == "confirmed" and not b["can_pay"]
    assert Decimal(str(b["payment"]["amount"])) == Decimal(str(b["total_amount_rub"]))
    # повторная оплата оплаченного бронирования блокируется
    r = await client.post(f"/api/bookings/{code}/pay", headers=buyer, json={"method": "sbp", "phone": "+79001234567"})
    assert r.status_code == 409 and r.json()["detail"] == "Бронирование уже оплачено"


async def test_auto_cancel_expired(client, buyer):
    from app.services.booking_service import expire_overdue_bookings

    details, fare, free = await pick_flight(client)
    code = (await book(client, buyer, details, fare, free[:2])).json()["booking_code"]
    async with get_sessionmaker()() as session:
        await session.execute(text("UPDATE flights.booking_route SET expiration_datetime = NOW() - interval '1 minute'"
                                   " WHERE booking_code = :c"), {"c": code})
        await session.commit()
        assert await expire_overdue_bookings(session) >= 1
    b = (await client.get(f"/api/bookings/{code}", headers=buyer)).json()
    assert b["status"] == "cancelled" and b["tickets"] == []
    after = (await client.get(f"/api/flights/{details['flight_id']}")).json()
    assert after["available_seats"] == details["available_seats"]  # места освобождены
    r = await client.post(f"/api/bookings/{code}/pay", headers=buyer, json=GOOD_CARD)
    assert r.status_code == 409


async def test_cancel_rules(client, buyer):
    # ожидающее оплаты — отменяется
    details, fare, free = await pick_flight(client)
    code = (await book(client, buyer, details, fare, [free[0]])).json()["booking_code"]
    r = await client.post(f"/api/bookings/{code}/cancel", headers=buyer)
    assert r.status_code == 200 and not r.json()["refunded"]
    assert (await client.post(f"/api/bookings/{code}/cancel", headers=buyer)).status_code == 409
    # оплаченное невозвратное — нельзя
    details, fare, free = await pick_flight(client, rate_code="SU-ECO-P")
    code = (await book(client, buyer, details, fare, [free[0]])).json()["booking_code"]
    await client.post(f"/api/bookings/{code}/pay", headers=buyer, json=GOOD_CARD)
    r = await client.post(f"/api/bookings/{code}/cancel", headers=buyer)
    assert r.status_code == 409 and "возврат" in r.json()["detail"]
    # оплаченное возвратное — отмена с возвратом средств
    details, fare, free = await pick_flight(client, rate_code="SU-ECO-F")
    code = (await book(client, buyer, details, fare, [free[0]])).json()["booking_code"]
    await client.post(f"/api/bookings/{code}/pay", headers=buyer, json=GOOD_CARD)
    r = await client.post(f"/api/bookings/{code}/cancel", headers=buyer)
    assert r.status_code == 200 and r.json()["refunded"]
    b = (await client.get(f"/api/bookings/{code}", headers=buyer)).json()
    assert b["payment"]["payment_status"] == "refunded"


async def test_multi_segment_booking(client, buyer):
    r = await client.get("/api/flights/search", params={"origin": "LED", "destination": "VVO", "date": DATE,
                                                         "max_stops": 1})
    itinerary = r.json()["items"][0]
    segments = []
    for seg in itinerary["segments"]:
        d = (await client.get(f"/api/flights/{seg['flight_id']}")).json()
        free = [s["number"] for row in d["seatmap"]["rows"] for s in row["seats"] if s and not s["occupied"]]
        segments.append({"flight_id": seg["flight_id"], "ticket_rate_id": seg["fare"]["ticket_rate_id"],
                         "seats": free[:1]})
    r = await client.post("/api/bookings", headers=buyer, json={"segments": segments, "passengers": [passenger()]})
    assert r.status_code == 201, r.text
    b = r.json()
    assert len(b["tickets"]) == 2 and b["route"].startswith("LED") and b["route"].endswith("VVO")
    # сегменты в обратном порядке не стыкуются
    r = await client.post("/api/bookings", headers=buyer, json={"segments": segments[::-1],
                                                               "passengers": [passenger()]})
    assert r.status_code in (409, 422)


async def test_history_filters(client, buyer):
    details, fare, free = await pick_flight(client)
    c1 = (await book(client, buyer, details, fare, [free[0]])).json()["booking_code"]
    c2 = (await book(client, buyer, details, fare, [free[1]])).json()["booking_code"]
    await client.post(f"/api/bookings/{c2}/pay", headers=buyer, json=GOOD_CARD)
    all_items = (await client.get("/api/bookings", headers=buyer)).json()
    assert {c1, c2} <= {b["booking_code"] for b in all_items}
    confirmed = (await client.get("/api/bookings", params={"status": "confirmed"}, headers=buyer)).json()
    assert [b["booking_code"] for b in confirmed] == [c2]
    tomorrow = (dt.date.today() + dt.timedelta(days=1)).isoformat()
    assert (await client.get("/api/bookings", params={"date_from": tomorrow}, headers=buyer)).json() == []
