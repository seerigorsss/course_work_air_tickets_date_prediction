"""Модульные тесты вспомогательных функций."""
import datetime as dt
import math
from decimal import Decimal

import pytest

from app.parser.demo_pricing import DEMAND_HORIZON, days_curve, demand_factor, demo_flight_price, flight_profile
from app.schemas import validators as v
from app.schemas.booking import _luhn_ok
from app.security import hash_password, verify_password
from app.services.seatmap import all_seats, build_seat_map, is_valid_seat, row_letters
from app.utils.timeutil import local_to_utc


def test_seatmap_generation():
    assert row_letters("3-3") == list("ABCDEF")
    assert row_letters("3-4-3") == list("ABCDEFGHJK")  # буква I не используется
    seats = all_seats("2-3", 98)
    assert len(seats) == 98 and seats[0] == "1A" and seats[-1] == "20C"
    assert is_valid_seat("12F", "3-3", 189) and not is_valid_seat("12G", "3-3", 189)
    sm = build_seat_map(1, "2-4-2", 16, ["1A", "2H"])
    assert sm.occupied_count == 2 and sm.available == 14
    assert sm.rows[0].seats[2] is None  # проход после блока из двух кресел


def test_passport_validation():
    assert v.passport_number("45 06 123456", "RU") == "4506123456"
    assert v.passport_number("751234567", "RU") == "751234567"
    assert v.passport_number("ab1234567", "DE") == "AB1234567"
    with pytest.raises(ValueError):
        v.passport_number("12345", "RU")
    with pytest.raises(ValueError):
        v.passport_number("12", "DE")


def test_other_validators():
    assert v.person_name("  Анна-Мария  ") == "Анна-Мария"
    with pytest.raises(ValueError):
        v.person_name("R2D2")
    assert v.flight_number("su 1402") == "SU1402"
    with pytest.raises(ValueError):
        v.birth_date(dt.date.today() + dt.timedelta(days=1))
    with pytest.raises(ValueError):
        v.birth_date(dt.date.today() - dt.timedelta(days=365 * 10), min_age=14)
    assert _luhn_ok("4111111111111111") and not _luhn_ok("4111111111111112")


def test_password_hashing():
    h = hash_password("secret1")
    assert verify_password("secret1", h) and not verify_password("secret2", h)
    assert not verify_password("secret1", "garbage")


def test_timezones():
    moment = local_to_utc(dt.datetime(2026, 12, 1, 10, 0), "Asia/Vladivostok")
    assert moment == dt.datetime(2026, 12, 1, 0, 0, tzinfo=dt.timezone.utc)


def test_demo_price_curve_shape():
    """Минимум цены демо-модели — за 5–7 недель до вылета, максимум — в последние дни."""
    values = {d: days_curve(d) for d in range(0, 121)}
    best = min(values, key=values.get)
    assert 30 <= best <= 50
    assert values[0] > values[best] * 1.5


def test_demo_flight_profiles():
    """У каждого рейса свой профиль цены, однозначно определяемый номером рейса."""
    numbers = ["SU1020", "SU1024", "SU1030", "DP6070", "S71010", "U62620", "5N0035", "TK0414"]
    profiles = {n: flight_profile(n) for n in numbers}
    assert profiles["SU1020"] == flight_profile("SU1020")
    for p in profiles.values():
        assert 0.96 <= p.level <= 1.12 and 30 <= p.sweet_spot <= 55
        assert 0.70 <= p.late_surge <= 1.15 and 0.0028 <= p.early_slope <= 0.0048
    assert len({p.sweet_spot for p in profiles.values()}) >= 4
    # минимум кривой рейса — около его «выгодного окна», в последние дни цена заметно выше
    for p in profiles.values():
        values = {d: days_curve(d, p.sweet_spot, p.late_surge, p.early_slope) for d in range(0, 121)}
        best = min(values, key=values.get)
        assert abs(best - p.sweet_spot) <= 8 and values[0] > values[best] * 1.5


def test_demo_flight_price():
    departure = dt.date(2026, 10, 15)  # четверг вне сезона
    price = demo_flight_price(4000, "SU1020", departure, departure - dt.timedelta(days=40))
    assert price == demo_flight_price(4000, "SU1020", departure, departure - dt.timedelta(days=40))
    assert price % 10 == 0 and 3000 < price < 5500
    # перед вылетом дороже, чем в выгодный период; цена пропорциональна базовому тарифу
    assert demo_flight_price(4000, "SU1020", departure, departure - dt.timedelta(days=1)) > price * Decimal("1.3")
    assert abs(demo_flight_price(8000, "SU1020", departure, departure - dt.timedelta(days=40)) - 2 * price) <= 10
    # новогодние даты дороже обычных
    holiday = dt.date(2026, 12, 31)
    assert demo_flight_price(4000, "SU1020", holiday, holiday - dt.timedelta(days=40)) > price


def test_demo_demand_factor():
    """Спрос на конкретный вылет — плавное случайное блуждание: у каждого вылета своя траектория."""
    departure = dt.date(2026, 10, 15)
    path = [demand_factor("SU1020", departure, d) for d in range(0, DEMAND_HORIZON + 10)]
    assert path == [demand_factor("SU1020", departure, d) for d in range(0, DEMAND_HORIZON + 10)]
    assert all(f == 1.0 for f in path[DEMAND_HORIZON:])  # в начале продаж — типичный уровень
    assert all(0.7 < f < 1.4 for f in path)
    assert max(abs(a / b - 1) for a, b in zip(path, path[1:])) < 0.01  # без скачков от дня ко дню
    # траектории разных вылетов различаются, в среднем спрос типичный
    ends = [demand_factor("SU1020", departure + dt.timedelta(days=k), 0) for k in range(300)]
    assert len(set(ends)) > 250
    mean_log = sum(math.log(f) for f in ends) / len(ends)
    assert abs(mean_log) < 0.03 and 0.03 < max(abs(math.log(f)) for f in ends) < 0.35
    # цена демо-модели пропорциональна множителю спроса
    import app.parser.demo_pricing as demo
    for days in (5, 40, 90):
        observed = departure - dt.timedelta(days=days)
        with_demand = demo_flight_price(40000, "SU1020", departure, observed)
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(demo, "demand_factor", lambda *args: 1.0)
            without = demo_flight_price(40000, "SU1020", departure, observed)
        assert float(with_demand / without) == pytest.approx(demand_factor("SU1020", departure, days), abs=0.002)


def test_connection_url_normalization(monkeypatch):
    """localhost → 127.0.0.1 и отключение SSL для локального сервера; явные параметры сохраняются."""
    from app.config import get_settings
    from app.database import connection_url

    settings = get_settings()
    monkeypatch.setattr(settings, "database_url", "postgresql+asyncpg://u:p@localhost:5432/db")
    url = connection_url()
    assert url.host == "127.0.0.1" and url.query["ssl"] == "disable"
    monkeypatch.setattr(settings, "database_url", "postgresql+asyncpg://u:p@localhost/db?ssl=require")
    assert connection_url().query["ssl"] == "require"
    monkeypatch.setattr(settings, "database_url", "postgresql+asyncpg://u:p@db.example.com/db")
    url = connection_url()
    assert url.host == "db.example.com" and "ssl" not in url.query


def test_connection_error_explanations():
    import asyncpg

    from app.dbcheck import explain_connection_error

    assert "CP1251" in explain_connection_error(asyncpg.ConnectionDoesNotExistError("closed"))
    assert "не запущен" in explain_connection_error(ConnectionRefusedError())
    assert "пароль" in explain_connection_error(asyncpg.InvalidPasswordError("bad"))
