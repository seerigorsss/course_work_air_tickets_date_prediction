"""
Общие фикстуры тестов.

Тесты выполняются на ОТДЕЛЬНОЙ БД: к имени рабочей базы из DATABASE_URL
(файл .env) добавляется суффикс ``_test`` — например ``airtickets_test``.
Тестовая база пересоздаётся при каждом запуске и заполняется уменьшенным
набором демонстрационных данных; рабочая база не затрагивается.
Другой адрес можно задать переменной окружения TEST_DATABASE_URL.
"""
import os
import tempfile
import uuid

from sqlalchemy.engine import make_url


def _test_database_url() -> str:
    """Адрес тестовой БД: TEST_DATABASE_URL или DATABASE_URL с суффиксом _test."""
    explicit = os.environ.get("TEST_DATABASE_URL")
    if explicit:
        url = make_url(explicit)
    else:
        from app.config import Settings  # читает .env и переменные окружения

        url = make_url(Settings().database_url)
        if not (url.database or "").endswith("_test"):
            url = url.set(database=f"{url.database or 'airtickets'}_test")
    # защита рабочих данных: тесты пересоздают схему, поэтому только база *_test
    if not (url.database or "").endswith("_test"):
        raise RuntimeError(f"Имя тестовой БД должно оканчиваться на _test, получено «{url.database}»")
    return url.render_as_string(hide_password=False)


# Настройки должны быть заданы до первого обращения к get_settings()
os.environ["DATABASE_URL"] = _test_database_url()
os.environ["BACKGROUND_TASKS_ENABLED"] = "false"
os.environ["DEMO_PROVIDER_FAILURE_RATE"] = "0"
os.environ["BACKUP_DIR"] = tempfile.mkdtemp(prefix="airtickets_backups_")
os.environ["PARSER_RETRIES"] = "1"

import httpx  # noqa: E402
import pytest  # noqa: E402

from app import cli  # noqa: E402
from app.database import dispose_engine, get_sessionmaker  # noqa: E402
from app.main import app  # noqa: E402
from app.parser.collector import parser_manager  # noqa: E402
from app.seed import seed_all  # noqa: E402
from app.services.auth_service import ensure_admin  # noqa: E402

ADMIN_LOGIN, ADMIN_PASSWORD = "admin", "admin123"


@pytest.fixture(scope="session", autouse=True)
async def database():
    """Пересоздаёт тестовую БД и загружает данные."""
    await cli.init_db(reset=True)
    async with get_sessionmaker()() as session:
        await seed_all(session, past_days=5, future_days=25, buyers=3, bookings=40, history_days=40)
    async with get_sessionmaker()() as session:
        await ensure_admin(session, ADMIN_LOGIN, ADMIN_PASSWORD, "Тестовый администратор")
    parser_manager.transport = httpx.ASGITransport(app=app)
    parser_manager.retry_delay = 0
    yield
    await dispose_engine()


@pytest.fixture(scope="session")
async def client():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def register_buyer(client: httpx.AsyncClient) -> dict:
    """Регистрирует нового покупателя; возвращает заголовки авторизации."""
    email = f"user_{uuid.uuid4().hex[:10]}@example.com"
    response = await client.post("/api/auth/register", json={
        "email": email, "password": "secret1", "first_name": "Игорь", "last_name": "Сироткин",
        "date_of_birth": "2003-05-14", "nationality": "RU", "phone": "+7 900 123-45-67",
    })
    assert response.status_code == 201, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.fixture
async def buyer(client):
    return await register_buyer(client)


@pytest.fixture(scope="session")
async def admin(client):
    response = await client.post("/api/auth/admin/login", json={"login": ADMIN_LOGIN, "password": ADMIN_PASSWORD})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}
