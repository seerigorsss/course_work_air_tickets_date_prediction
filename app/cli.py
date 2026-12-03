"""
Утилита командной строки для администратора системы.

Примеры::

    python -m app.cli setup                 # создать БД, таблицы, демо-данные и администратора
    python -m app.cli init-db [--reset]     # создать БД и таблицы (--reset — пересоздать схему)
    python -m app.cli seed                  # заполнить демонстрационными данными
    python -m app.cli create-admin --login admin --password secret
    python -m app.cli backup                # создать резервную копию
    python -m app.cli collect               # однократно запустить сбор цен (сервер должен быть запущен)
    python -m app.cli check-db              # диагностика подключения к PostgreSQL
    python -m app.cli upgrade               # обновить ранее созданную БД до текущей версии
    python -m app.cli backtest [--all]      # ретроспективная проверка алгоритма «Когда лучше купить?»
"""
import argparse
import datetime as dt
import asyncio
import sys
from pathlib import Path

import asyncpg
from sqlalchemy import func, select

from app import dbcheck
from app.config import BASE_DIR, get_settings
from app.database import SCHEMA, dispose_engine, get_sessionmaker

SQL_DIR = BASE_DIR / "sql"
SQL_FILES = ["01_schema.sql", "02_extensions.sql", "03_triggers.sql", "04_indexes.sql"]

DEFAULT_ADMIN_LOGIN = "admin"
DEFAULT_ADMIN_PASSWORD = "admin123"


async def create_database_if_missing() -> bool:
    """Создаёт базу данных, если её нет. Возвращает True, если БД создана."""
    name = dbcheck.asyncpg_params()["database"]
    conn = await dbcheck.connect(database="postgres")
    try:
        exists = await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", name)
        if not exists:
            try:
                await conn.execute(f'CREATE DATABASE "{name}" ENCODING \'UTF8\' TEMPLATE template0')
            except asyncpg.PostgresError:
                # локаль кластера несовместима с UTF8 — создаём с параметрами по умолчанию
                await conn.execute(f'CREATE DATABASE "{name}"')
            return True
        return False
    finally:
        await conn.close()


async def init_db(reset: bool = False) -> None:
    """Создаёт схему flights и все объекты БД из SQL-скриптов."""
    if await create_database_if_missing():
        print(f"Создана база данных {dbcheck.asyncpg_params()['database']}")
    conn = await dbcheck.connect(attempts=1)
    try:
        exists = await conn.fetchval("SELECT 1 FROM information_schema.schemata WHERE schema_name = $1", SCHEMA)
        if exists and not reset:
            print(f"Схема {SCHEMA} уже существует — пропуск (используйте --reset для пересоздания)")
            return
        if exists:
            await conn.execute(f"DROP SCHEMA {SCHEMA} CASCADE")
            print(f"Схема {SCHEMA} удалена")
        for name in SQL_FILES:
            await conn.execute((SQL_DIR / name).read_text(encoding="utf-8"))
            print(f"Выполнен скрипт sql/{name}")
    finally:
        await conn.close()


async def seed(light: bool = False) -> None:
    from app.seed import DEMO_BUYER_EMAIL, DEMO_BUYER_PASSWORD, seed_all

    async with get_sessionmaker()() as session:
        if light:
            stats = await seed_all(session, past_days=10, future_days=30, buyers=5, bookings=60, history_days=30)
        else:
            stats = await seed_all(session)
    print("Демонстрационные данные загружены:", ", ".join(f"{k}={v}" for k, v in stats.items()))
    print(f"Демо-покупатель: {DEMO_BUYER_EMAIL} / {DEMO_BUYER_PASSWORD}")


async def create_admin(login: str, password: str, full_name: str) -> None:
    from app.services.auth_service import ensure_admin

    async with get_sessionmaker()() as session:
        await ensure_admin(session, login, password, full_name)
    print(f"Администратор «{login}» сохранён")


async def setup(light: bool = False) -> None:
    """Полная подготовка: БД, схема, демо-данные (если БД пуста), администратор по умолчанию."""
    from app.models import AdminUser, AirCompany

    await init_db(reset=False)
    async with get_sessionmaker()() as session:
        empty = not await session.scalar(select(func.count()).select_from(AirCompany))
        has_admin = bool(await session.scalar(select(func.count()).select_from(AdminUser)))
    if empty:
        await seed(light)
    else:
        print("Данные уже загружены — заполнение пропущено")
        await upgrade()  # база могла быть создана предыдущей версией системы
    if not has_admin:
        await create_admin(DEFAULT_ADMIN_LOGIN, DEFAULT_ADMIN_PASSWORD, "Администратор системы")
        print(f"Вход администратора: {DEFAULT_ADMIN_LOGIN} / {DEFAULT_ADMIN_PASSWORD} (смените пароль!)")


async def upgrade() -> None:
    """Обновляет структуру и демонстрационные данные ранее созданной БД."""
    from app.migrate import upgrade_database

    info = await upgrade_database()
    if not info["initialized"]:
        print("База данных ещё не создана — выполните python -m app.cli setup")
        return
    print("Структура БД: " + ("обновлена (sql/06_upgrade.sql)" if info["schema"] else "актуальна"))
    if info["demo_history"]:
        print(f"Демонстрационная история цен пересоздана: {info['demo_history']} наблюдений")
    else:
        print("Демонстрационная история цен: актуальна")


async def backup() -> None:
    from app.services.backup_service import create_backup

    info = await create_backup(automatic=False)
    print(f"Резервная копия создана: {Path(get_settings().backup_dir) / info.name} ({info.size_bytes} байт)")


async def collect() -> None:
    from app.parser.collector import parser_manager

    run_id = await parser_manager.start("manual")
    print(f"Запущен сбор цен (запуск №{run_id})...")
    await parser_manager.wait()
    print("Сбор завершён. Подробности — в журнале парсера (панель администратора)")


async def backtest(flights: int, all_flights: bool, numbers, window: int) -> None:
    """Ретроспективная проверка алгоритма рекомендаций на истории цен (см. app/backtest.py)."""
    import time

    from app.backtest import format_report, load_flights, run_backtest

    async with get_sessionmaker()() as session:
        data = await load_flights(session, None if all_flights or numbers else flights, numbers)
    if not data:
        print("Нет наблюдений цен для проверки")
        return
    started = time.time()
    print(f"Ретроспективная проверка по {len(data)} рейсам за последние {window} дней...")
    result = run_backtest(data, dt.date.today(), window,
                          progress=lambda number, n, total: print(f"  [{n}/{total}] {number}", flush=True))
    print()
    print(format_report(result))
    print(f"\nВремя расчёта: {time.time() - started:.0f} с")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description="Управление системой бронирования")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("setup", help="создать БД, загрузить демо-данные и администратора")
    p.add_argument("--light", action="store_true", help="уменьшенный объём демо-данных")
    p = sub.add_parser("init-db", help="создать БД и таблицы")
    p.add_argument("--reset", action="store_true", help="удалить и пересоздать схему (ВСЕ ДАННЫЕ БУДУТ УДАЛЕНЫ)")
    p = sub.add_parser("seed", help="заполнить БД демонстрационными данными")
    p.add_argument("--light", action="store_true", help="уменьшенный объём демо-данных")
    p = sub.add_parser("create-admin", help="создать администратора или сменить его пароль")
    p.add_argument("--login", required=True)
    p.add_argument("--password", required=True)
    p.add_argument("--name", default="Администратор системы")
    sub.add_parser("backup", help="создать резервную копию БД")
    sub.add_parser("collect", help="однократно собрать цены (нужен запущенный сервер для демо-источника)")
    sub.add_parser("check-db", help="диагностика подключения к PostgreSQL")
    sub.add_parser("upgrade", help="обновить ранее созданную БД до текущей версии (данные сохраняются)")
    p = sub.add_parser("backtest", help="ретроспективная проверка алгоритма «Когда лучше купить?» на истории цен")
    p.add_argument("--flights", type=int, default=10, help="число рейсов (по умолчанию 10, разные маршруты)")
    p.add_argument("--all", action="store_true", help="все рейсы расписания")
    p.add_argument("--flight", action="append", help="номер рейса (можно указать несколько раз)")
    p.add_argument("--window", type=int, default=90, help="вылеты за последние N дней (по умолчанию 90)")
    args = parser.parse_args(argv)
    if args.command == "check-db":
        return asyncio.run(dbcheck.diagnose())

    async def run():
        try:
            if args.command == "setup":
                await setup(args.light)
            elif args.command == "init-db":
                await init_db(args.reset)
            elif args.command == "seed":
                await seed(args.light)
            elif args.command == "create-admin":
                if len(args.password) < 6:
                    raise SystemExit("Пароль должен содержать не менее 6 символов")
                await create_admin(args.login, args.password, args.name)
            elif args.command == "backup":
                await backup()
            elif args.command == "collect":
                await collect()
            elif args.command == "upgrade":
                await upgrade()
            elif args.command == "backtest":
                await backtest(args.flights, args.all, args.flight, args.window)
        finally:
            await dispose_engine()

    try:
        asyncio.run(run())
    except (OSError, asyncio.TimeoutError, asyncpg.PostgresConnectionError, asyncpg.InvalidPasswordError,
            asyncpg.InvalidAuthorizationSpecificationError, asyncpg.CannotConnectNowError,
            asyncpg.InvalidCatalogNameError) as exc:
        print("Ошибка подключения к PostgreSQL.\n" + dbcheck.explain_connection_error(exc), file=sys.stderr)
        if isinstance(exc, (asyncpg.ConnectionDoesNotExistError, ConnectionError)):
            # драйвер мог не прочитать ответ сервера (сообщение в CP1251) — уточняем причину напрямую
            try:
                answer = asyncio.run(dbcheck.server_login_answer())
                print(f"\nПрямая проверка входа — ответ сервера:\n    {answer}", file=sys.stderr)
            except Exception:  # диагностика не должна мешать выводу основной ошибки
                pass
        return 1
    except asyncpg.PostgresError as exc:
        print(f"Ошибка PostgreSQL: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    except RuntimeError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
