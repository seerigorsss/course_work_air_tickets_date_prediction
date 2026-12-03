"""
Точка входа веб-приложения «Программная система бронирования авиабилетов».

Запуск::

    uvicorn app.main:app --host 0.0.0.0 --port 8000

Документация API (Swagger UI): http://localhost:8000/api/docs
"""
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.api import admin, auth, bookings, flights, mock_provider, public
from app.background import runner
from app.config import BASE_DIR, get_settings
from app.database import dispose_engine
from app.errors import register_error_handlers
from app.migrate import upgrade_database
from app.web import pages

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Запуск и остановка фоновых задач вместе с сервером."""
    settings = get_settings()
    try:
        # база, созданная предыдущей версией системы, обновляется автоматически (идемпотентно)
        await upgrade_database()
    except Exception:  # сервер должен запуститься, даже если обновление не удалось
        logging.getLogger("airtickets").exception("Не удалось обновить структуру БД — выполните python -m app.cli upgrade")
    if settings.background_tasks_enabled:
        await runner.start()
    try:
        yield
    finally:
        if settings.background_tasks_enabled:
            await runner.stop()
        await dispose_engine()


def create_app() -> FastAPI:
    """Создаёт и настраивает экземпляр приложения FastAPI."""
    settings = get_settings()
    application = FastAPI(
        title=settings.app_name,
        version="1.0.0",
        description=(
            "Веб-приложение для поиска, сравнения и бронирования авиабилетов с подсистемой анализа "
            "цен. Для вызова защищённых методов получите токен через /api/auth/login (покупатель) "
            "или /api/auth/admin/login (администратор) и нажмите «Authorize»."
        ),
        lifespan=lifespan,
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )
    register_error_handlers(application)
    for module in (auth, public, flights, bookings, admin, mock_provider):
        application.include_router(module.router)
    application.include_router(pages.router)
    application.mount("/static", StaticFiles(directory=str(BASE_DIR / "app" / "static")), name="static")
    return application


app = create_app()
