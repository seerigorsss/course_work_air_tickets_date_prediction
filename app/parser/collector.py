"""
Процесс сбора цен из внешних источников (парсер).

Возможности (ТЗ п. 4.1.1.2, 4.2.5):
  * запуск/остановка администратором и запуск по расписанию;
  * журналирование успешных и неуспешных запросов, ошибок, предупреждений;
  * повтор запросов при временных сбоях источника;
  * данные сохраняются после обработки каждого маршрута, а номер
    следующего маршрута («курсор») — в записи запуска, поэтому прерванный
    сбор возобновляется с места остановки без потери собранного;
  * повторный сбор в тот же день не создаёт дубликатов (UPSERT).
"""
import asyncio
import datetime as dt
from decimal import Decimal
from typing import Dict, List, Optional, Sequence, Tuple

import httpx
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.database import get_sessionmaker
from app.errors import ConflictError, ValidationFailed
from app.models import Airport, ClassType, ParserLog, ParserRun, ParserSettings, PriceObservation
from app.parser.sources import SOURCES, PriceQuote, PriceSource, SourceError
from app.utils.timeutil import utcnow


async def get_parser_settings(session: AsyncSession) -> ParserSettings:
    """Настройки парсера (создаются при отсутствии)."""
    settings = await session.get(ParserSettings, 1)
    if settings is None:
        settings = ParserSettings(id=1, enabled=False, interval_minutes=360, depth_days=90, step_days=3,
                                  sources=["demo"], routes=[])
        session.add(settings)
        await session.commit()
    return settings


async def write_log(session: AsyncSession, level: str, message: str, run_id: Optional[int] = None,
                    source: Optional[str] = None, route: Optional[str] = None,
                    http_status: Optional[int] = None) -> None:
    """Добавляет запись в журнал парсера (фиксируется вызывающим кодом)."""
    session.add(ParserLog(run_id=run_id, level=level, message=message, source=source, route=route,
                          http_status=http_status))


async def save_quotes(session: AsyncSession, source: str, origin_id: int, dest_id: int,
                      departure_date: dt.date, quotes: Sequence[PriceQuote]) -> int:
    """
    Сохраняет предложения как наблюдения цен (UPSERT по суточному ключу).
    На каждый рейс (перевозчик + номер рейса + класс) остаётся одна,
    минимальная, цена в сутки.
    """
    today = dt.date.today()
    best: Dict[Tuple[str, str, str], PriceQuote] = {}
    for q in quotes:
        if q.price <= 0:
            continue
        cls = q.class_type if q.class_type in ClassType.__members__ else "Economy"
        q.flight_number = (q.flight_number or "").replace(" ", "").upper()[:10]
        key = (q.carrier or "", q.flight_number, cls)
        if key not in best or q.price < best[key].price:
            q.class_type = cls
            best[key] = q
    if not best:
        return 0
    rows = [{
        "source": source,
        "source_airport_id": origin_id,
        "dest_airport_id": dest_id,
        "carrier_code": q.carrier or "",
        "flight_number": q.flight_number,
        "class_type": ClassType(q.class_type),
        "departure_date": departure_date,
        "observed_at": utcnow(),
        "observed_on": today,
        "days_before": max(0, (departure_date - today).days),
        "price": q.price.quantize(Decimal("0.01")),
        "currency": (q.currency or "RUB")[:3],
    } for q in best.values()]
    stmt = insert(PriceObservation).values(rows)
    stmt = stmt.on_conflict_do_update(
        index_elements=["source", "source_airport_id", "dest_airport_id", "departure_date",
                        "carrier_code", "flight_number", "class_type", "observed_on"],
        set_={"price": stmt.excluded.price, "observed_at": stmt.excluded.observed_at,
              "days_before": stmt.excluded.days_before, "currency": stmt.excluded.currency},
    )
    await session.execute(stmt)
    return len(rows)


class ParserManager:
    """Управляет фоновым процессом сбора цен (один процесс на экземпляр приложения)."""

    def __init__(self) -> None:
        self._task: Optional[asyncio.Task] = None
        self._stop_event: Optional[asyncio.Event] = None
        self.current_run_id: Optional[int] = None
        #: HTTP-транспорт (подменяется в тестах для обращения к приложению без сети).
        self.transport: Optional[httpx.AsyncBaseTransport] = None
        #: Пауза между повторными попытками, секунд (базовое значение).
        self.retry_delay = 0.5

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def mark_stale_runs(self) -> None:
        """Помечает «зависшие» запуски (после аварийной остановки сервера) как прерванные."""
        if self.running:
            return
        async with get_sessionmaker()() as session:
            await session.execute(
                update(ParserRun).where(ParserRun.status == "running")
                .values(status="interrupted", finished_at=utcnow())
            )
            await session.commit()

    async def start(self, trigger: str = "manual") -> int:
        """Запускает сбор; при наличии прерванного запуска — продолжает его."""
        if self.running:
            raise ConflictError("Сбор данных уже выполняется")
        await self.mark_stale_runs()
        async with get_sessionmaker()() as session:
            cfg = await get_parser_settings(session)
            routes = [list(r) for r in (cfg.routes or [])]
            sources = [s for s in (cfg.sources or []) if s in SOURCES]
            if not routes:
                raise ValidationFailed("Не заданы маршруты для сбора данных")
            if not sources:
                raise ValidationFailed("Не выбран ни один источник данных")

            last = await session.scalar(select(ParserRun).order_by(ParserRun.run_id.desc()).limit(1))
            start_index, resumed_from = 0, None
            if (last is not None and last.status == "interrupted"
                    and last.routes_total == len(routes) and last.routes_done < len(routes)):
                start_index, resumed_from = last.routes_done, last.run_id
                trigger = "resume"
            run = ParserRun(status="running", trigger_type=trigger, routes_total=len(routes),
                            routes_done=start_index, resumed_from=resumed_from)
            session.add(run)
            await session.flush()
            if resumed_from:
                msg = (f"Возобновление сбора после прерванного запуска №{resumed_from}: "
                       f"с маршрута {start_index + 1} из {len(routes)}")
            else:
                msg = f"Запуск сбора ({trigger}): маршрутов {len(routes)}, источники: {', '.join(sources)}"
            await write_log(session, "INFO", msg, run.run_id)
            await session.commit()
            run_id = run.run_id
            depth, step = cfg.depth_days, cfg.step_days

        self._stop_event = asyncio.Event()
        self.current_run_id = run_id
        self._task = asyncio.create_task(self._run(run_id, routes, sources, depth, step, start_index))
        return run_id

    async def stop(self, timeout: float = 30.0) -> bool:
        """Останавливает текущий сбор; уже собранные данные сохраняются."""
        if not self.running:
            return False
        assert self._stop_event is not None and self._task is not None
        self._stop_event.set()
        try:
            await asyncio.wait_for(asyncio.shield(self._task), timeout=timeout)
        except asyncio.TimeoutError:
            self._task.cancel()
        return True

    async def wait(self) -> None:
        """Ожидает завершения текущего сбора (используется в тестах и CLI)."""
        if self._task is not None:
            await self._task

    def _stopped(self) -> bool:
        return self._stop_event is not None and self._stop_event.is_set()

    async def _fetch_with_retry(self, source: PriceSource, client: httpx.AsyncClient, session: AsyncSession,
                                run_id: int, origin: str, dest: str, day: dt.date) -> List[PriceQuote]:
        retries = get_settings().parser_retries
        for attempt in range(retries + 1):
            try:
                return await source.fetch(client, origin, dest, day)
            except SourceError as exc:
                if not exc.retryable or attempt == retries:
                    raise
                await write_log(session, "WARNING",
                                f"{day}: {exc.message}; повторная попытка {attempt + 1} из {retries}",
                                run_id, source.name, f"{origin}-{dest}", exc.http_status)
                await asyncio.sleep(self.retry_delay * (2 ** attempt))
        return []

    async def _run(self, run_id: int, routes: List[List[str]], sources: List[str],
                   depth: int, step: int, start_index: int) -> None:
        """Основной цикл сбора (выполняется как фоновая задача asyncio)."""
        settings = get_settings()
        sm = get_sessionmaker()
        totals = {"records": 0, "errors": 0}
        status = "success"
        try:
            async with httpx.AsyncClient(timeout=settings.parser_http_timeout, transport=self.transport) as client:
                async with sm() as session:
                    for name in sources:
                        if not SOURCES[name].is_configured():
                            await write_log(session, "WARNING", f"Источник «{SOURCES[name].title}» не настроен "
                                            "и будет пропущен", run_id, name)
                    await session.commit()

                for idx in range(start_index, len(routes)):
                    if self._stopped():
                        status = "interrupted"
                        break
                    if not await self._collect_route(sm, client, run_id, routes[idx], sources, depth, step,
                                                     idx, totals):
                        status = "interrupted"
                        break
        except Exception as exc:  # непредвиденный сбой: прерываем с возможностью возобновления
            status = "interrupted"
            async with sm() as session:
                await write_log(session, "ERROR", f"Аварийное завершение сбора: {exc.__class__.__name__}: {exc}",
                                run_id)
                await session.commit()
        finally:
            if status == "success" and totals["errors"]:
                status = "partial" if totals["records"] else "failed"
            async with sm() as session:
                run = await session.get(ParserRun, run_id)
                if run is not None:
                    run.status = status
                    run.finished_at = utcnow()
                    titles = {"success": "успешно", "partial": "с ошибками", "failed": "неуспешно",
                              "interrupted": "прерван (будет продолжен при следующем запуске)"}
                    await write_log(
                        session, "INFO" if status == "success" else "WARNING",
                        f"Сбор завершён {titles[status]}: сохранено наблюдений {run.records_saved}, "
                        f"ошибок {run.errors_count}, обработано маршрутов {run.routes_done} из {run.routes_total}",
                        run_id)
                    await session.commit()
            self.current_run_id = None

    async def _collect_route(self, sm, client: httpx.AsyncClient, run_id: int, route: List[str],
                             sources: List[str], depth: int, step: int, idx: int, totals: Dict[str, int]) -> bool:
        """
        Собирает цены по одному маршруту и фиксирует результат в БД.
        Возвращает False, если сбор был остановлен посреди маршрута
        (курсор при этом не сдвигается — маршрут будет обработан повторно).
        """
        origin, dest = route[0], route[1]
        label = f"{origin}-{dest}"
        async with sm() as session:
            airports = {a.iata_code: a for a in (await session.scalars(
                select(Airport).where(Airport.iata_code.in_([origin, dest]))
            )).all()}
            run = await session.get(ParserRun, run_id)
            if origin not in airports or dest not in airports:
                await write_log(session, "ERROR", f"Маршрут {label}: аэропорт не найден в справочнике",
                                run_id, route=label)
                run.routes_done = idx + 1
                run.errors_count += 1
                totals["errors"] += 1
                await session.commit()
                return True

            saved = ok = failed = 0
            today = dt.date.today()
            for offset in range(1, depth + 1, step):
                if self._stopped():
                    await session.commit()  # уже собранное по маршруту сохраняется
                    return False
                day = today + dt.timedelta(days=offset)
                for name in sources:
                    source = SOURCES[name]
                    if not source.is_configured():
                        continue
                    try:
                        quotes = await self._fetch_with_retry(source, client, session, run_id, origin, dest, day)
                        ok += 1
                    except SourceError as exc:
                        failed += 1
                        await write_log(session, "ERROR", f"{day}: {exc.message}", run_id, name, label,
                                        exc.http_status)
                        continue
                    saved += await save_quotes(session, name, airports[origin].airport_id,
                                               airports[dest].airport_id, day, quotes)

            run.routes_done = idx + 1
            run.records_saved += saved
            run.errors_count += failed
            totals["records"] += saved
            totals["errors"] += failed
            await write_log(session, "INFO" if not failed else "WARNING",
                            f"Маршрут {label}: успешных запросов {ok}, неуспешных {failed}, "
                            f"сохранено наблюдений {saved}", run_id, route=label)
            await session.commit()
        return True


#: Единственный экземпляр менеджера парсера.
parser_manager = ParserManager()


async def observations_total(session: AsyncSession) -> int:
    return int(await session.scalar(select(func.count()).select_from(PriceObservation)) or 0)
