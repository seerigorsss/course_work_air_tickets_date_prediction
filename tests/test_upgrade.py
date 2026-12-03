"""
Обновление базы данных, созданной предыдущей версией системы.

В предыдущей версии наблюдения цен хранились по маршруту и авиакомпании
(без номера рейса). Тесты приводят тестовую БД к старому формату и
проверяют, что обновление меняет структуру, заменяет демонстрационную
историю цен историей по рейсам и не трогает остальные данные.
"""
import datetime as dt

import pytest
from sqlalchemy import text

from app import migrate
from app.database import get_sessionmaker
from app.errors import ServiceUnavailableError
from app.migrate import upgrade_database
from app.services import backup_service

# структура таблицы наблюдений предыдущей версии: номер рейса необязателен и не входит в ключ
DOWNGRADE_SQL = """
SET search_path = flights;
TRUNCATE price_observation;
ALTER TABLE price_observation DROP CONSTRAINT price_observation_flight_key;
DROP INDEX IF EXISTS idx_priceobs_flight;
ALTER TABLE price_observation ALTER COLUMN flight_number DROP NOT NULL;
ALTER TABLE price_observation ALTER COLUMN flight_number DROP DEFAULT;
ALTER TABLE price_observation
    ADD UNIQUE (source, source_airport_id, dest_airport_id, departure_date, carrier_code, class_type, observed_on);
"""

# данные предыдущей версии: демо-история без номеров рейсов и одно наблюдение из реального источника
LEGACY_ROWS = """
INSERT INTO price_observation (source, source_airport_id, dest_airport_id, carrier_code, flight_number,
                               departure_date, observed_on, days_before, price)
SELECT 'demo', s.airport_id, d.airport_id, c.code, NULL,
       CAST(:today AS date) + n, CAST(:today AS date) - 1, n + 1, 4000 + 10 * n
  FROM airport s, airport d, (VALUES ('SU'), ('DP')) AS c(code), generate_series(1, 30) AS n
 WHERE s.iata_code = 'SVO' AND d.iata_code = 'LED';

INSERT INTO price_observation (source, source_airport_id, dest_airport_id, carrier_code, flight_number,
                               departure_date, observed_on, days_before, price)
SELECT 'travelpayouts', s.airport_id, d.airport_id, 'SU', 'SU6015',
       CAST(:today AS date) + 14, CAST(:today AS date) - 2, 16, 3500
  FROM airport s, airport d
 WHERE s.iata_code = 'SVO' AND d.iata_code = 'LED';
"""


async def downgrade():
    """Приводит таблицу наблюдений к формату предыдущей версии."""
    async with get_sessionmaker()() as session:
        raw = await (await session.connection()).get_raw_connection()
        await raw.driver_connection.execute(DOWNGRADE_SQL)
        await session.commit()
        await session.execute(text("RESET search_path"))
        for statement in LEGACY_ROWS.split(";\n\n"):
            await session.execute(text(statement), {"today": dt.date.today()})
        await session.commit()


async def state():
    """Сводка состояния таблицы наблюдений."""
    async with get_sessionmaker()() as session:
        row = (await session.execute(text("""
            SELECT COUNT(*) FILTER (WHERE source = 'demo')                                             AS demo,
                   COUNT(*) FILTER (WHERE source = 'demo' AND COALESCE(flight_number, '') = '')         AS legacy,
                   COUNT(*) FILTER (WHERE source = 'travelpayouts' AND flight_number = 'SU6015'
                                      AND price = 3500)                                                 AS real_rows,
                   COUNT(*) FILTER (WHERE source = 'demo' AND NOT EXISTS (
                        SELECT 1 FROM flight f WHERE f.flight_number = po.flight_number
                           AND f.source_airport_id = po.source_airport_id
                           AND f.dest_airport_id = po.dest_airport_id))                                AS unknown_flights
              FROM price_observation po"""))).one()
        key = await session.scalar(text("""
            SELECT pg_get_constraintdef(oid) FROM pg_constraint
             WHERE conrelid = 'flights.price_observation'::regclass AND contype = 'u'"""))
        nullable = await session.scalar(text("""
            SELECT is_nullable FROM information_schema.columns
             WHERE table_schema = 'flights' AND table_name = 'price_observation' AND column_name = 'flight_number'"""))
    return {"demo": row.demo, "legacy": row.legacy, "real_rows": row.real_rows,
            "unknown_flights": row.unknown_flights, "key": key or "", "nullable": nullable}


def assert_current(info):
    assert info["legacy"] == 0 and info["unknown_flights"] == 0 and info["demo"] > 1000
    assert info["real_rows"] == 1  # наблюдения из реальных источников сохранены
    assert "flight_number" in info["key"] and info["nullable"] == "NO"


async def test_upgrade_from_previous_version(client):
    counts_before = await table_counts()
    await downgrade()
    old = await state()
    assert old["legacy"] == 60 and "flight_number" not in old["key"] and old["nullable"] == "YES"

    result = await upgrade_database(history_days=40)
    assert result["initialized"] and result["schema"] is True and result["demo_history"] > 1000
    info = await state()
    assert_current(info)
    assert info["demo"] == result["demo_history"]
    # остальные данные не затронуты
    assert await table_counts() == counts_before

    # повторный запуск ничего не меняет
    again = await upgrade_database(history_days=40)
    assert again == {"initialized": True, "schema": False, "demo_history": 0}
    assert await state() == info

    # после обновления анализ цен работает по рейсам
    date = (dt.date.today() + dt.timedelta(days=9)).isoformat()
    found = (await client.get("/api/flights/search", params={"origin": "SVO", "destination": "LED", "date": date,
                                                             "max_stops": 0})).json()["items"]
    r = await client.get(f"/api/flights/{found[0]['segments'][0]['flight_id']}/price-advice")
    assert r.status_code == 200 and r.json()["scope"] == "flight" and r.json()["recommendation"]["status"] == "ok"
    await remove_real_rows()


async def test_outdated_demo_history_is_regenerated(client):
    """
    Демо-история, созданная прежней версией модели цен, пересоздаётся при обновлении;
    изменение тарифов администратором (все цены авиакомпании в одно и то же число раз)
    к пересозданию не приводит.
    """
    async def outdated():
        async with get_sessionmaker()() as session:
            return await migrate.demo_history_outdated(session)

    async def execute(sql):
        async with get_sessionmaker()() as session:
            await session.execute(text(sql))
            await session.commit()

    assert await outdated() is False
    # «тарифы подорожали на 10 %» — отношение цен к модели одинаковое
    await execute("UPDATE price_observation SET price = ROUND(price * 1.1, -1) WHERE source = 'demo'")
    assert await outdated() is False
    # «прежняя модель»: отклонения от текущей модели различаются от наблюдения к наблюдению
    await execute("UPDATE price_observation SET price = ROUND(price * (1 + 0.05 * (observation_id % 3 - 1)), -1) "
                  "WHERE source = 'demo'")
    assert await outdated() is True
    counts_before = await table_counts()
    result = await upgrade_database(history_days=40)
    assert result["schema"] is False and result["demo_history"] > 1000
    assert await outdated() is False and await table_counts() == counts_before
    assert (await upgrade_database(history_days=40))["demo_history"] == 0


async def test_restored_old_backup_is_upgraded(client, admin, monkeypatch):
    """Резервная копия предыдущей версии после восстановления приводится к текущей версии."""
    major = await backup_service.server_major_version()
    try:
        backup_service._tool("pg_dump", major)
        backup_service._tool("pg_restore", major)
    except ServiceUnavailableError:
        pytest.skip("утилиты pg_dump/pg_restore не найдены")
    monkeypatch.setattr(migrate, "DEMO_HISTORY_DAYS", 40)
    await downgrade()
    backup = await backup_service.create_backup(automatic=False)  # копия «старой версии»
    try:
        await upgrade_database()
        r = await client.post(f"/api/admin/backups/{backup.name}/restore", headers=admin)
        assert r.status_code == 200, r.text
        assert "обновлены до текущей версии" in r.json()["message"]
        assert_current(await state())
    finally:
        backup_service.delete_backup(backup.name)
        await upgrade_database()
        await remove_real_rows()


async def table_counts():
    async with get_sessionmaker()() as session:
        row = (await session.execute(text("""
            SELECT (SELECT COUNT(*) FROM flight) AS flights, (SELECT COUNT(*) FROM booking_route) AS bookings,
                   (SELECT COUNT(*) FROM ticket) AS tickets, (SELECT COUNT(*) FROM buyer) AS buyers,
                   (SELECT COUNT(*) FROM payment) AS payments, (SELECT COUNT(*) FROM parser_log) AS logs"""))).one()
    return tuple(row)


async def remove_real_rows():
    async with get_sessionmaker()() as session:
        await session.execute(text("DELETE FROM price_observation WHERE source = 'travelpayouts'"))
        await session.commit()
