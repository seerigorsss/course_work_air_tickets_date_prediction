"""Парсер цен: настройки, запуск/остановка, журнал, ошибки источника, возобновление."""
import datetime as dt
import json

import httpx
import pytest
from sqlalchemy import text

from app.config import get_settings
from app.database import get_sessionmaker
from app.parser.collector import parser_manager
from app.parser.sources.travelpayouts import TravelpayoutsSource

SETTINGS = {"interval_minutes": 60, "depth_days": 6, "step_days": 3, "sources": ["demo"],
            "routes": [["SVO", "KZN"], ["KZN", "SVO"], ["LED", "KZN"]], "enabled": False}


async def _status(client, admin):
    return (await client.get("/api/admin/parser", headers=admin)).json()


_ROUTE_ROWS = """
      FROM price_observation po
      JOIN airport s ON s.airport_id = po.source_airport_id
      JOIN airport d ON d.airport_id = po.dest_airport_id
     WHERE po.source = 'demo' AND po.observed_on = :today AND po.departure_date > :today
       AND s.iata_code || '-' || d.iata_code = ANY(:routes)
"""


async def _todays_rows(delete: bool = False):
    """Сегодняшние наблюдения демо-источника по маршрутам из настроек (выборка или удаление)."""
    params = {"today": dt.date.today(), "routes": ["-".join(r) for r in SETTINGS["routes"]]}
    async with get_sessionmaker()() as session:
        if delete:
            await session.execute(text(
                "DELETE FROM price_observation WHERE observation_id IN (SELECT po.observation_id" + _ROUTE_ROWS + ")"),
                params)
            await session.commit()
            return []
        return (await session.execute(text("""
            SELECT s.iata_code AS origin, d.iata_code AS destination, po.departure_date, po.carrier_code,
                   po.flight_number, po.price, po.days_before,
                   EXISTS (SELECT 1 FROM flight f
                            WHERE f.flight_number = po.flight_number AND f.departure_date = po.departure_date
                              AND f.source_airport_id = po.source_airport_id
                              AND f.dest_airport_id = po.dest_airport_id) AS scheduled""" + _ROUTE_ROWS), params)).all()


async def test_settings_validation(client, admin):
    r = await client.put("/api/admin/parser/settings", headers=admin, json=dict(SETTINGS, routes=[["SVO", "SVO"]]))
    assert r.status_code == 422
    r = await client.put("/api/admin/parser/settings", headers=admin, json=dict(SETTINGS, sources=["unknown"]))
    assert r.status_code == 422
    r = await client.put("/api/admin/parser/settings", headers=admin, json=SETTINGS)
    assert r.status_code == 200 and r.json()["routes"] == SETTINGS["routes"]


async def test_demo_provider_quotes_scheduled_flights(client):
    """Демо-источник отдаёт по одному предложению на каждый рейс расписания (с номером рейса)."""
    date = (dt.date.today() + dt.timedelta(days=6)).isoformat()
    found = (await client.get("/api/flights/search", params={"origin": "SVO", "destination": "LED", "date": date,
                                                             "max_stops": 0})).json()["items"]
    scheduled = sorted(item["segments"][0]["flight_number"] for item in found)
    params = {"origin": "SVO", "destination": "LED", "departure_date": date}
    r = await client.get("/mock-provider/v1/prices", params=params)
    assert r.status_code == 200 and r.json()["success"] and r.json()["currency"] == "RUB"
    quotes = r.json()["data"]
    assert sorted(q["flight_number"] for q in quotes) == scheduled and len(scheduled) >= 2
    assert all(q["carrier"] == "SU" and q["class"] == "Economy" and q["price"] > 0 for q in quotes)
    # цены детерминированы: повторный запрос в тот же день даёт те же значения
    assert (await client.get("/mock-provider/v1/prices", params=params)).json()["data"] == quotes
    # прошедшая дата и маршрут без рейсов — пустой ответ; неизвестный аэропорт — ошибка источника
    past = dict(params, departure_date=(dt.date.today() - dt.timedelta(days=1)).isoformat())
    assert (await client.get("/mock-provider/v1/prices", params=past)).json()["data"] == []
    assert (await client.get("/mock-provider/v1/prices", params=dict(params, destination="ARH"))).json()["data"] == []
    assert (await client.get("/mock-provider/v1/prices", params=dict(params, origin="XXX"))).json()["success"] is False


async def test_collect_and_logs(client, admin):
    await client.put("/api/admin/parser/settings", headers=admin, json=SETTINGS)
    # как будто парсер сегодня ещё не запускался: убираем сегодняшний срез цен по маршрутам
    await _todays_rows(delete=True)
    before = (await _status(client, admin))["observations_total"]
    r = await client.post("/api/admin/parser/start", params={"schedule": "false"}, headers=admin)
    assert r.status_code == 200 and r.json()["running"]
    # повторный запуск во время работы запрещён
    assert (await client.post("/api/admin/parser/start", headers=admin)).status_code == 409
    await parser_manager.wait()
    status = await _status(client, admin)
    assert not status["running"]
    assert status["last_run"]["status"] == "success"
    assert status["last_run"]["routes_done"] == 3
    assert status["observations_total"] > before
    logs = (await client.get("/api/admin/parser/logs", params={"run_id": status["last_run"]["run_id"]},
                             headers=admin)).json()
    messages = [item["message"] for item in logs["items"]]
    assert any("Маршрут SVO-KZN" in m for m in messages)
    assert any("Сбор завершён успешно" in m for m in messages)
    # каждое наблюдение относится к конкретному рейсу расписания
    rows = await _todays_rows()
    assert len(rows) == status["observations_total"] - before
    assert {(r.origin, r.destination) for r in rows} == {tuple(route) for route in SETTINGS["routes"]}
    for row in rows:
        assert row.scheduled and row.flight_number.startswith(row.carrier_code) and row.price > 0
        assert row.days_before == (row.departure_date - dt.date.today()).days
    # повторный сбор в тот же день не создаёт дубликатов
    total = status["observations_total"]
    await client.post("/api/admin/parser/start", params={"schedule": "false"}, headers=admin)
    await parser_manager.wait()
    assert (await _status(client, admin))["observations_total"] == total


async def test_source_errors_are_logged(client, admin, monkeypatch):
    await client.put("/api/admin/parser/settings", headers=admin, json=dict(SETTINGS, routes=[["SVO", "KZN"]]))
    monkeypatch.setattr(get_settings(), "demo_provider_failure_rate", 1.0)
    await client.post("/api/admin/parser/start", params={"schedule": "false"}, headers=admin)
    await parser_manager.wait()
    status = await _status(client, admin)
    assert status["last_run"]["status"] == "failed" and status["last_run"]["errors_count"] > 0
    errors = (await client.get("/api/admin/parser/logs", params={"level": "ERROR"}, headers=admin)).json()
    assert errors["total"] > 0 and errors["items"][0]["http_status"] == 503
    warnings = (await client.get("/api/admin/parser/logs", params={"level": "WARNING", "q": "повторная"},
                                 headers=admin)).json()
    assert warnings["total"] > 0


async def test_stop_and_resume(client, admin, monkeypatch):
    """Остановка после первого маршрута и продолжение с места остановки."""
    await client.put("/api/admin/parser/settings", headers=admin, json=SETTINGS)
    original = parser_manager._collect_route

    async def stop_after_first(*args, **kwargs):
        result = await original(*args, **kwargs)
        parser_manager._stop_event.set()
        return result

    monkeypatch.setattr(parser_manager, "_collect_route", stop_after_first)
    await client.post("/api/admin/parser/start", params={"schedule": "false"}, headers=admin)
    await parser_manager.wait()
    first = (await _status(client, admin))["last_run"]
    assert first["status"] == "interrupted" and first["routes_done"] == 1

    monkeypatch.setattr(parser_manager, "_collect_route", original)
    await client.post("/api/admin/parser/start", params={"schedule": "false"}, headers=admin)
    await parser_manager.wait()
    second = (await _status(client, admin))["last_run"]
    assert second["trigger_type"] == "resume" and second["resumed_from"] == first["run_id"]
    assert second["status"] == "success" and second["routes_done"] == 3


async def test_stop_endpoint_disables_schedule(client, admin):
    await client.put("/api/admin/parser/settings", headers=admin, json=dict(SETTINGS, enabled=True))
    r = await client.post("/api/admin/parser/stop", headers=admin)
    assert r.status_code == 200 and r.json()["enabled"] is False and r.json()["next_run_at"] is None
    runs = (await client.get("/api/admin/parser/runs", headers=admin)).json()
    assert runs and all(run["status"] != "running" for run in runs)


async def test_travelpayouts_parsing(monkeypatch):
    """Разбор ответа Aviasales Data API (без обращения к сети)."""
    import datetime as dt

    day = dt.date(2026, 12, 1)
    payload = {"success": True, "currency": "rub", "data": [
        {"origin": "MOW", "destination": "LED", "price": 3500, "airline": "SU", "flight_number": "6015",
         "departure_at": "2026-12-01T10:15:00+03:00"},
        {"origin": "MOW", "destination": "LED", "price": 2100, "airline": "DP", "flight_number": "6070",
         "departure_at": "2026-12-02T10:15:00+03:00"},  # другая дата — пропускается
    ]}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["token"] == "secret"
        return httpx.Response(200, text=json.dumps(payload))

    monkeypatch.setattr(get_settings(), "travelpayouts_token", "secret")
    source = TravelpayoutsSource()
    assert source.is_configured()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        quotes = await source.fetch(http, "SVO", "LED", day)
    assert len(quotes) == 1 and quotes[0].carrier == "SU" and quotes[0].flight_number == "SU6015"

    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(401, text="no"))) as http:
        from app.parser.sources.base import SourceError
        with pytest.raises(SourceError) as err:
            await source.fetch(http, "SVO", "LED", day)
        assert err.value.http_status == 401 and not err.value.retryable
