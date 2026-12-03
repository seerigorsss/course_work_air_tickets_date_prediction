"""
Фоновые задачи сервера:
  * аннулирование неоплаченных бронирований по истечении срока (ТЗ п. 4.2.4);
  * запуск парсера цен по расписанию (ТЗ п. 4.1.1.2);
  * автоматическое резервное копирование БД не реже раза в сутки (ТЗ п. 4.2.3).
"""
import asyncio
import datetime as dt
import logging
import time
from typing import Optional

from sqlalchemy import select

from app.config import get_settings
from app.database import get_sessionmaker
from app.errors import AppError
from app.models import ParserRun
from app.parser.collector import get_parser_settings, parser_manager
from app.services import backup_service
from app.services.booking_service import expire_overdue_bookings
from app.utils.timeutil import utcnow

logger = logging.getLogger("airtickets.background")


async def parser_next_run_at(session) -> Optional[dt.datetime]:
    """Момент следующего запуска парсера по расписанию (None — расписание выключено)."""
    cfg = await get_parser_settings(session)
    if not cfg.enabled:
        return None
    last = await session.scalar(select(ParserRun).order_by(ParserRun.run_id.desc()).limit(1))
    if last is None:
        return utcnow()
    return last.started_at + dt.timedelta(minutes=cfg.interval_minutes)


class BackgroundRunner:
    """Периодически выполняет служебные задачи в цикле asyncio."""

    #: Периоды проверок, секунд.
    PARSER_CHECK = 30
    BACKUP_CHECK = 600

    def __init__(self) -> None:
        self._task: Optional[asyncio.Task] = None
        self._last = {"expire": 0.0, "parser": 0.0, "backup": 0.0}

    async def start(self) -> None:
        await parser_manager.mark_stale_runs()
        self._task = asyncio.create_task(self._loop())
        logger.info("Фоновые задачи запущены")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        await parser_manager.stop(timeout=5)

    async def _loop(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # фоновая задача не должна завершаться из-за единичного сбоя
                logger.exception("Ошибка фоновой задачи")
            await asyncio.sleep(5)

    def _due(self, key: str, period: float) -> bool:
        now = time.monotonic()
        if now - self._last[key] >= period:
            self._last[key] = now
            return True
        return False

    async def tick(self) -> None:
        """Одна итерация: выполняет задачи, срок которых наступил."""
        if backup_service.maintenance["active"]:
            return
        settings = get_settings()
        if self._due("expire", settings.expire_check_seconds):
            async with get_sessionmaker()() as session:
                count = await expire_overdue_bookings(session)
                if count:
                    logger.info("Аннулировано просроченных бронирований: %s", count)

        if self._due("parser", self.PARSER_CHECK) and not parser_manager.running:
            async with get_sessionmaker()() as session:
                next_at = await parser_next_run_at(session)
            if next_at is not None and next_at <= utcnow():
                try:
                    await parser_manager.start("schedule")
                except AppError as exc:
                    logger.warning("Парсер не запущен по расписанию: %s", exc.message)

        if settings.auto_backup_enabled and self._due("backup", self.BACKUP_CHECK):
            last = backup_service.last_auto_backup_time()
            if last is None or utcnow() - last >= dt.timedelta(hours=settings.auto_backup_hours):
                try:
                    info = await backup_service.create_backup(automatic=True)
                    logger.info("Создана автоматическая резервная копия %s", info.name)
                except AppError as exc:
                    logger.warning("Автоматическое резервное копирование не выполнено: %s", exc.message)


runner = BackgroundRunner()
