"""
Подключение утилит командной строки к PostgreSQL и диагностика проблем
подключения (команда ``python -m app.cli check-db``).

Модуль повторяет попытки подключения при временных сбоях (например,
контейнер Docker ещё запускается) и переводит низкоуровневые ошибки
драйвера asyncpg в понятные рекомендации.
"""
import asyncio
import socket
from typing import List, Optional

import asyncpg
from sqlalchemy.engine import make_url

from app.config import get_settings
from app.database import SCHEMA, connection_url
from app.pgprobe import SQLSTATE_HINTS, probe_login

#: Ошибки, при которых имеет смысл повторить попытку подключения.
TRANSIENT_ERRORS = (
    asyncpg.ConnectionDoesNotExistError,
    asyncpg.CannotConnectNowError,
    asyncio.TimeoutError,
    OSError,  # включает ConnectionRefusedError и ConnectionResetError
)


def asyncpg_params(database: Optional[str] = None, host: Optional[str] = None) -> dict:
    """Параметры asyncpg.connect() из DATABASE_URL (с нормализацией хоста и SSL)."""
    url = connection_url()
    params = {
        "host": host or url.host or "127.0.0.1",
        "port": url.port or 5432,
        "user": url.username,
        "password": url.password,
        "database": database or url.database,
        "timeout": 10,
    }
    ssl = url.query.get("ssl") or url.query.get("sslmode")
    if isinstance(ssl, str):
        params["ssl"] = ssl
    return params


async def connect(database: Optional[str] = None, attempts: int = 4, delay: float = 2.0) -> asyncpg.Connection:
    """Подключается к PostgreSQL, повторяя попытку при временных сбоях."""
    params = asyncpg_params(database)
    for attempt in range(1, attempts + 1):
        try:
            return await asyncpg.connect(**params)
        except TRANSIENT_ERRORS as exc:
            if attempt == attempts:
                raise
            print(f"PostgreSQL {params['host']}:{params['port']} не отвечает ({type(exc).__name__}: {exc}); "
                  f"повтор через {delay:.0f} с (попытка {attempt + 1} из {attempts})...")
            await asyncio.sleep(delay)
    raise RuntimeError("unreachable")


def explain_connection_error(exc: BaseException) -> str:
    """Понятное описание ошибки подключения с рекомендациями."""
    params = asyncpg_params()
    where = f"{params['host']}:{params['port']}"
    user = params["user"]
    if isinstance(exc, asyncpg.InvalidPasswordError):
        return f"Неверный пароль пользователя «{user}». Исправьте пароль в DATABASE_URL в файле .env."
    if isinstance(exc, asyncpg.InvalidAuthorizationSpecificationError):
        return (f"Сервер отклонил пользователя «{user}»: {exc}\n"
                "Проверьте имя пользователя в DATABASE_URL и правила доступа в pg_hba.conf.")
    if isinstance(exc, asyncpg.InvalidCatalogNameError):
        return f"База данных не найдена: {exc}. Выполните python -m app.cli setup — она будет создана."
    if isinstance(exc, asyncpg.CannotConnectNowError):
        return f"PostgreSQL ещё запускается или останавливается ({exc}). Подождите немного и повторите."
    if isinstance(exc, ConnectionRefusedError):
        return (f"На {where} никто не принимает подключения: PostgreSQL не запущен или слушает другой порт.\n"
                "  • Windows: запустите службу postgresql-x64-NN (Win+R → services.msc);\n"
                "  • Docker: docker compose up -d, затем docker compose ps;\n"
                "  • проверьте порт в DATABASE_URL (по умолчанию 5432).")
    if isinstance(exc, socket.gaierror):
        return f"Не удалось определить адрес хоста «{params['host']}» — проверьте DATABASE_URL."
    if isinstance(exc, asyncio.TimeoutError):
        return f"Сервер {where} не ответил за отведённое время — проверьте адрес и межсетевой экран."
    if isinstance(exc, (asyncpg.ConnectionDoesNotExistError, ConnectionError)):
        return (f"Соединение с {where} установилось, но драйвер не получил понятного ответа сервера.\n"
                "Возможные причины:\n"
                "  1. Сервер отказал во входе (неверный пароль, пользователь или правило pg_hba.conf),\n"
                "     но прислал сообщение в кодировке CP1251, которое драйвер не смог прочитать —\n"
                "     типично для PostgreSQL на русской Windows. Проверьте пароль в DATABASE_URL.\n"
                "  2. Порт занят другим процессом, который принимает соединение и закрывает его\n"
                "     (Docker Desktop/WSL с остановленным контейнером, второй экземпляр PostgreSQL).\n"
                "     Проверка: Windows — netstat -ano | findstr :5432 ; Linux/macOS — lsof -i :5432\n"
                "  3. Контейнер Docker ещё инициализирует базу — подождите 15–30 с и повторите.\n"
                "  4. Антивирус или межсетевой экран обрывает локальные соединения с PostgreSQL.\n"
                "Подробная проверка: python -m app.cli check-db")
    return f"{type(exc).__name__}: {exc}"


async def server_login_answer(host: Optional[str] = None) -> str:
    """
    Выполняет прямую проверку входа с учётными данными из DATABASE_URL
    (в служебную БД postgres) и возвращает ответ сервера с рекомендацией.
    """
    params = asyncpg_params(database="postgres", host=host)
    ok, text, code = await probe_login(params["host"], params["port"], params["user"] or "postgres",
                                       params["password"], "postgres")
    if ok:
        return "вход с паролем из DATABASE_URL выполнен успешно"
    hint = SQLSTATE_HINTS.get(code or "", "")
    return f"{text}" + (f"\n    → {hint}" if hint else "")


async def _try_tcp(host: str, port: int) -> Optional[str]:
    """Пробует открыть TCP-соединение; возвращает None при успехе или текст ошибки."""
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=3)
        writer.close()
        return None
    except Exception as exc:  # диагностика: интересует любая ошибка
        return f"{type(exc).__name__}: {exc}"


async def _try_pg(host: str, ssl: Optional[str]) -> str:
    """Пробует подключиться к служебной БД postgres; возвращает строку результата."""
    params = asyncpg_params(database="postgres", host=host)
    if ssl is None:
        params.pop("ssl", None)
    else:
        params["ssl"] = ssl
    try:
        conn = await asyncpg.connect(**params)
    except Exception as exc:
        return f"ОШИБКА — {type(exc).__name__}: {exc}"
    try:
        version = await conn.fetchval("SHOW server_version")
        return f"OK — PostgreSQL {version}"
    finally:
        await conn.close()


async def diagnose() -> int:
    """Проверяет подключение по всем адресам хоста и в разных режимах SSL."""
    raw = make_url(get_settings().database_url)
    url = connection_url()
    port = url.port or 5432
    print(f"DATABASE_URL: {raw.render_as_string(hide_password=True)}")
    print(f"Фактически используется: {url.render_as_string(hide_password=True)}")
    print(f"Пароль задан: {'да' if raw.password else 'НЕТ'}\n")

    hosts: List[str] = []
    try:
        for info in socket.getaddrinfo(raw.host or "localhost", port, type=socket.SOCK_STREAM):
            if info[4][0] not in hosts:
                hosts.append(info[4][0])
    except socket.gaierror as exc:
        print(f"Не удалось разрешить имя хоста «{raw.host}»: {exc}")
        return 1
    if url.host not in hosts:
        hosts.append(url.host)

    working = False
    for host in hosts:
        print(f"Адрес {host}:{port}")
        tcp_error = await _try_tcp(host, port)
        if tcp_error:
            print(f"  TCP:                 нет соединения — {tcp_error}")
            continue
        print("  TCP:                 порт открыт")
        host_ok = False
        for title, ssl in (("без SSL (disable)", "disable"), ("SSL по умолчанию (prefer)", None)):
            result = await _try_pg(host, ssl)
            host_ok = host_ok or result.startswith("OK")
            print(f"  {title:<26} {result}")
        working = working or host_ok
        if not host_ok:
            # драйвер мог не прочитать ответ сервера (например, в CP1251) — спросим сервер напрямую
            print(f"  {'Ответ сервера при входе':<26} {await server_login_answer(host)}")

    print()
    if not working:
        print("Ни по одному адресу подключиться не удалось.")
        print("Сравните с psql:  psql -h 127.0.0.1 -p {} -U {} -d postgres".format(port, url.username))
        return 1

    # Подключение работает — проверим целевую базу и схему
    try:
        conn = await connect(attempts=1)
    except asyncpg.InvalidCatalogNameError:
        print(f"Сервер доступен, база «{url.database}» ещё не создана — выполните python -m app.cli setup")
        return 0
    except Exception as exc:
        # ответ сервера мог прийти в CP1251 и быть не прочитан драйвером — уточняем напрямую
        params = asyncpg_params()
        ok, answer, code = await probe_login(params["host"], params["port"], params["user"] or "postgres",
                                             params["password"], params["database"])
        if code == "3D000":
            print(f"Сервер доступен, база «{url.database}» ещё не создана — выполните python -m app.cli setup")
            return 0
        print(f"Подключение к базе «{url.database}» не удалось. Ответ сервера: {answer}")
        hint = SQLSTATE_HINTS.get(code or "")
        print(f"  → {hint}" if hint else explain_connection_error(exc))
        return 1
    try:
        has_schema = await conn.fetchval("SELECT 1 FROM information_schema.schemata WHERE schema_name = $1", SCHEMA)
    finally:
        await conn.close()
    print(f"База «{url.database}» доступна, схема {SCHEMA}: {'создана' if has_schema else 'ещё не создана (выполните setup)'}")
    return 0
