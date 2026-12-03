"""
Обновление ранее созданной базы данных до текущей версии.

Обновление состоит из двух идемпотентных шагов:
  1. структура — скрипт ``sql/06_upgrade.sql`` (номер рейса в ключе наблюдения цены);
  2. данные — демонстрационная история цен пересоздаётся, если она старого
     формата (без номеров рейсов) или создана прежней версией демонстрационной
     модели цен (проверяется по выборке наблюдений: цены пересчитываются
     текущей моделью). Наблюдения из реальных источников не затрагиваются.

Вызывается командой ``python -m app.cli upgrade``, при ``setup`` и
автоматически при запуске сервера.
"""
import logging
from typing import Dict, List, Optional

from sqlalchemy import func, select, text

from app.config import BASE_DIR
from app.database import SCHEMA, get_sessionmaker
from app.models import PriceObservation

logger = logging.getLogger("airtickets.migrate")

UPGRADE_SQL = BASE_DIR / "sql" / "06_upgrade.sql"

#: Глубина демонстрационной истории цен, создаваемой при обновлении, дней.
DEMO_HISTORY_DAYS = 240


async def upgrade_database(history_days: Optional[int] = None) -> Dict[str, object]:
    """
    Приводит БД к текущей версии. Возвращает сведения о выполненных действиях:
    ``schema`` (была ли изменена структура) и ``demo_history`` (число
    пересозданных демонстрационных наблюдений).

    :param history_days: глубина пересоздаваемой демонстрационной истории цен, дней
                         (по умолчанию ``DEMO_HISTORY_DAYS``).
    """
    if history_days is None:
        history_days = DEMO_HISTORY_DAYS
    result: Dict[str, object] = {"initialized": True, "schema": False, "demo_history": 0}
    async with get_sessionmaker()() as session:
        exists = await session.scalar(
            text("SELECT 1 FROM information_schema.tables WHERE table_schema = :s AND table_name = 'price_observation'"),
            {"s": SCHEMA})
        if not exists:
            result["initialized"] = False  # БД ещё не создана — обновлять нечего
            return result

        current = await session.scalar(text(
            "SELECT 1 FROM pg_constraint WHERE conname = 'price_observation_flight_key' "
            "AND conrelid = 'flights.price_observation'::regclass"))
        if not current:
            # скрипт содержит несколько команд — выполняем через «сырое» соединение asyncpg
            conn = await session.connection()
            raw = await conn.get_raw_connection()
            await raw.driver_connection.execute(UPGRADE_SQL.read_text(encoding="utf-8"))
            await session.commit()
            await session.execute(text("RESET search_path"))  # скрипт менял search_path соединения
            await session.commit()
            result["schema"] = True
            logger.info("Структура БД обновлена (sql/06_upgrade.sql)")

        legacy = await session.scalar(
            select(func.count()).select_from(PriceObservation)
            .where(PriceObservation.source == "demo", PriceObservation.flight_number == ""))
        if legacy or await demo_history_outdated(session):
            from app.seed import regenerate_demo_history

            result["demo_history"] = await regenerate_demo_history(session, history_days)
            logger.info("Демонстрационная история цен пересоздана: %s наблюдений", result["demo_history"])
    return result


async def demo_history_outdated(session, sample: int = 200) -> bool:
    """
    Создана ли демонстрационная история прежней версией модели цен.

    Цены выборки наблюдений (по всем рейсам) пересчитываются текущей моделью.
    Если модель та же, отношение «хранимая цена / пересчитанная» одинаково для всех
    наблюдений авиакомпании (оно отличается от 1, только если администратор изменил
    тарифы — это не повод пересоздавать историю). У истории прежней версии модели
    отношения заметно различаются.
    """
    from app.parser.demo_market import airline_base_fares, tracked_flights
    from app.parser.demo_pricing import demo_flight_price

    def query(spread: bool):
        q = (select(PriceObservation.flight_number, PriceObservation.departure_date, PriceObservation.observed_on,
                    PriceObservation.price)
             .where(PriceObservation.source == "demo", PriceObservation.days_before.between(1, 100)))
        if spread:  # выборка по всей таблице, а не первые наблюдения одного рейса
            q = q.where(func.mod(PriceObservation.observation_id, 97) == 0)
        return q.order_by(PriceObservation.observation_id).limit(sample)

    rows = (await session.execute(query(True))).all() or (await session.execute(query(False))).all()
    if not rows:
        return False
    base = await airline_base_fares(session)
    airline = {f.flight_number: f.aircompany_id for f in await tracked_flights(session)}
    ratios: Dict[int, List[float]] = {}
    for r in rows:
        company = airline.get(r.flight_number)
        if company is None or company not in base:
            continue  # рейс удалён из расписания или у авиакомпании нет тарифов
        model = demo_flight_price(base[company], r.flight_number, r.departure_date, r.observed_on)
        if model > 0:
            ratios.setdefault(company, []).append(float(r.price) / float(model))
    for values in ratios.values():
        values.sort()
        median = values[len(values) // 2]
        # допуск 1,5 % покрывает округление цен до 10 ₽
        if any(abs(v / median - 1) > 0.015 for v in values):
            return True
    return False
