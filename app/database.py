"""
Подключение к PostgreSQL через асинхронный драйвер asyncpg.

Все таблицы находятся в схеме ``flights`` (как в курсовой работе по БД),
поэтому для сессий дополнительно устанавливается ``search_path``, что
позволяет писать «сырые» SQL-запросы без явного указания схемы.
"""
from typing import AsyncIterator, Optional

from sqlalchemy import MetaData
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.config import get_settings

#: Имя схемы БД.
SCHEMA = "flights"

#: Имена локального (loopback) хоста.
_LOOPBACK = {"localhost", "127.0.0.1", "::1"}


class Base(DeclarativeBase):
    """Базовый класс ORM-моделей; все таблицы — в схеме ``flights``."""

    metadata = MetaData(schema=SCHEMA)


# Ленивая инициализация движка: позволяет тестам и утилите восстановления
# БД пересоздавать пул соединений.
_engine: Optional[AsyncEngine] = None
_sessionmaker: Optional[async_sessionmaker] = None


def connection_url() -> URL:
    """
    Адрес подключения к БД из настроек с нормализацией хоста.

    Имя ``localhost`` заменяется на ``127.0.0.1``: на Windows оно часто
    разрешается сначала в IPv6-адрес ``::1``, где порт 5432 может занимать
    посторонний процесс (WSL, Docker Desktop). Такой процесс принимает
    соединение и сразу закрывает его, а драйвер asyncpg, в отличие от psql,
    не пробует следующий адрес и завершается ошибкой
    «connection was closed in the middle of operation».
    """
    url = make_url(get_settings().database_url)
    host = (url.host or "").lower()
    if host == "localhost":
        url = url.set(host="127.0.0.1")
    # Для локального сервера шифрование не нужно, а отказ от SSL-согласования
    # исключает обрывы соединения на этом этапе (можно переопределить ?ssl=...).
    if host in _LOOPBACK and "ssl" not in url.query and "sslmode" not in url.query:
        url = url.update_query_dict({"ssl": "disable"})
    return url


def get_engine() -> AsyncEngine:
    """Возвращает (создавая при первом вызове) движок SQLAlchemy."""
    global _engine, _sessionmaker
    if _engine is None:
        settings = get_settings()
        _engine = create_async_engine(
            connection_url(),
            echo=settings.db_echo,
            pool_pre_ping=True,
            connect_args={"server_settings": {"search_path": f"{SCHEMA},public"}, "timeout": 15},
        )
        _sessionmaker = async_sessionmaker(_engine, expire_on_commit=False)
    return _engine


def get_sessionmaker() -> async_sessionmaker:
    """Фабрика асинхронных сессий."""
    get_engine()
    assert _sessionmaker is not None
    return _sessionmaker


async def dispose_engine() -> None:
    """Закрывает все соединения пула (перед восстановлением БД и при остановке)."""
    global _engine, _sessionmaker
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _sessionmaker = None


async def get_session() -> AsyncIterator[AsyncSession]:
    """Зависимость FastAPI: сессия БД на время обработки запроса."""
    async with get_sessionmaker()() as session:
        yield session
