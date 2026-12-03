"""
API администратора (ТЗ п. 4.1.1.2). Все маршруты требуют токен роли ``admin``.

  * справочники: авиакомпании, аэропорты, воздушные суда, тарифные планы;
  * расписание рейсов;
  * управление парсером, журнал парсера;
  * резервное копирование и восстановление БД;
  * отчёты о продажах, загрузке рейсов и доходах авиакомпаний.
"""
import datetime as dt
from typing import Any, Dict, List, Optional, Type

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_session
from app.deps import get_current_admin
from app.models import AdminUser, BookingRoute, BookingStatus, Buyer, Flight, ParserLog, ParserRun, PriceObservation
from app.parser.collector import get_parser_settings, observations_total, parser_manager
from app.parser.sources import SOURCES
from app.background import parser_next_run_at
from app.schemas.admin import (
    AirCompanyIn, AirCompanyOut, AircraftIn, AircraftOut, AirportIn, AirportOut, BackupOut, FlightAdminOut, FlightIn,
    MessageOut, Page, ParserLogOut, ParserRunOut, ParserSettingsIn, ParserStatusOut, TicketRateIn, TicketRateOut,
)
from app.services import admin_service, backup_service, reports_service
from app.services.crud import CrudService
from app.services.reports_service import ReportOut
from app.utils.timeutil import utcnow

router = APIRouter(prefix="/api/admin", tags=["Администрирование"], dependencies=[Depends(get_current_admin)])


class AdminMe(BaseModel):
    login: str
    full_name: str


@router.get("/me", response_model=AdminMe, summary="Текущий администратор")
async def me(admin: AdminUser = Depends(get_current_admin)):
    return AdminMe(login=admin.login, full_name=admin.full_name)


@router.get("/summary", summary="Сводка для главной страницы панели")
async def summary(session: AsyncSession = Depends(get_session)) -> Dict[str, Any]:
    by_status = dict((await session.execute(
        select(BookingRoute.booking_status, func.count()).group_by(BookingRoute.booking_status))).all())
    today = dt.date.today()
    return {
        "buyers": await session.scalar(select(func.count()).select_from(Buyer)),
        "flights_upcoming": await session.scalar(
            select(func.count()).select_from(Flight).where(Flight.departure_date >= today)),
        "bookings": {s.value: int(by_status.get(s, 0)) for s in BookingStatus},
        "observations": await session.scalar(select(func.count()).select_from(PriceObservation)),
        "parser_running": parser_manager.running,
    }


# -----------------------------------------------------------------------------
#  Справочники: фабрика однотипных CRUD-маршрутов
# -----------------------------------------------------------------------------
def _crud_routes(path: str, service: CrudService, in_schema: Type[BaseModel], out_schema: Type[BaseModel],
                 tag_title: str, custom_update=None) -> None:
    """Регистрирует маршруты list/get/create/update/delete для справочника."""
    page_schema = Page[out_schema]  # type: ignore[valid-type]

    async def list_items(q: Optional[str] = Query(None, description="Поиск по подстроке"),
                         aircompany_id: Optional[int] = Query(None, description="Фильтр по авиакомпании"),
                         limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0),
                         session: AsyncSession = Depends(get_session)):
        filters = {}
        if aircompany_id is not None and hasattr(service.model, "aircompany_id"):
            filters["aircompany_id"] = aircompany_id
        total, items = await service.list(session, q, filters, limit, offset)
        return page_schema(total=total, items=[out_schema.model_validate(i) for i in items])

    async def get_item(item_id: int, session: AsyncSession = Depends(get_session)):
        return out_schema.model_validate(await service.get(session, item_id))

    async def create_item(data: in_schema, session: AsyncSession = Depends(get_session)):  # type: ignore
        return out_schema.model_validate(await service.create(session, data.model_dump()))

    async def update_item(item_id: int, data: in_schema, session: AsyncSession = Depends(get_session)):  # type: ignore
        if custom_update is not None:
            return out_schema.model_validate(await custom_update(session, item_id, data))
        return out_schema.model_validate(await service.update(session, item_id, data.model_dump()))

    async def delete_item(item_id: int, session: AsyncSession = Depends(get_session)):
        await service.delete(session, item_id)
        return MessageOut(message=f"{service.title}: запись удалена")

    router.add_api_route(path, list_items, methods=["GET"], response_model=page_schema,
                         summary=f"{tag_title}: список")
    router.add_api_route(path + "/{item_id}", get_item, methods=["GET"], response_model=out_schema,
                         summary=f"{tag_title}: запись")
    router.add_api_route(path, create_item, methods=["POST"], response_model=out_schema,
                         status_code=status.HTTP_201_CREATED, summary=f"{tag_title}: добавить")
    router.add_api_route(path + "/{item_id}", update_item, methods=["PUT"], response_model=out_schema,
                         summary=f"{tag_title}: изменить")
    router.add_api_route(path + "/{item_id}", delete_item, methods=["DELETE"], response_model=MessageOut,
                         summary=f"{tag_title}: удалить")


_crud_routes("/aircompanies", admin_service.aircompanies, AirCompanyIn, AirCompanyOut, "Авиакомпании")
_crud_routes("/airports", admin_service.airports, AirportIn, AirportOut, "Аэропорты")
_crud_routes("/aircraft", admin_service.aircraft, AircraftIn, AircraftOut, "Воздушные суда",
             custom_update=admin_service.update_aircraft)
_crud_routes("/ticket-rates", admin_service.ticket_rates, TicketRateIn, TicketRateOut, "Тарифные планы")


# -----------------------------------------------------------------------------
#  Рейсы
# -----------------------------------------------------------------------------
@router.get("/flights", response_model=Page[FlightAdminOut], summary="Рейсы: расписание")
async def list_flights(
    date_from: Optional[dt.date] = None, date_to: Optional[dt.date] = None,
    aircompany_id: Optional[int] = None, q: Optional[str] = None,
    limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_session),
):
    total, items = await admin_service.list_flights(session, date_from, date_to, aircompany_id, q, limit, offset)
    return Page[FlightAdminOut](total=total, items=items)


@router.get("/flights/{flight_id}", response_model=FlightAdminOut, summary="Рейсы: запись")
async def get_flight(flight_id: int, session: AsyncSession = Depends(get_session)):
    return admin_service.flight_admin_out(await admin_service.get_flight_admin(session, flight_id))


@router.post("/flights", response_model=FlightAdminOut, status_code=status.HTTP_201_CREATED,
             summary="Рейсы: добавить")
async def create_flight(data: FlightIn, session: AsyncSession = Depends(get_session)):
    return await admin_service.create_flight(session, data)


@router.put("/flights/{flight_id}", response_model=FlightAdminOut, summary="Рейсы: изменить")
async def update_flight(flight_id: int, data: FlightIn, session: AsyncSession = Depends(get_session)):
    return await admin_service.update_flight(session, flight_id, data)


@router.delete("/flights/{flight_id}", response_model=MessageOut, summary="Рейсы: удалить")
async def delete_flight(flight_id: int, session: AsyncSession = Depends(get_session)):
    await admin_service.delete_flight(session, flight_id)
    return MessageOut(message="Рейс удалён")


# -----------------------------------------------------------------------------
#  Парсер
# -----------------------------------------------------------------------------
async def _parser_status(session: AsyncSession) -> ParserStatusOut:
    cfg = await get_parser_settings(session)
    await session.refresh(cfg)
    runs = (await session.scalars(select(ParserRun).order_by(ParserRun.run_id.desc()).limit(2))).all()
    current = None
    if parser_manager.running and parser_manager.current_run_id:
        current = await session.get(ParserRun, parser_manager.current_run_id)
        if current is not None:
            await session.refresh(current)
    last = next((r for r in runs if r.status != "running"), None)
    return ParserStatusOut(
        enabled=cfg.enabled,
        running=parser_manager.running,
        interval_minutes=cfg.interval_minutes,
        depth_days=cfg.depth_days,
        step_days=cfg.step_days,
        sources=list(cfg.sources or []),
        available_sources=[name for name, src in SOURCES.items()],
        routes=[list(r) for r in (cfg.routes or [])],
        current_run=ParserRunOut.model_validate(current) if current else None,
        last_run=ParserRunOut.model_validate(last) if last else None,
        next_run_at=await parser_next_run_at(session),
        observations_total=await observations_total(session),
    )


@router.get("/parser", response_model=ParserStatusOut, summary="Парсер: состояние и настройки")
async def parser_status(session: AsyncSession = Depends(get_session)):
    return await _parser_status(session)


@router.put("/parser/settings", response_model=ParserStatusOut, summary="Парсер: изменить настройки")
async def parser_settings(data: ParserSettingsIn, session: AsyncSession = Depends(get_session)):
    unknown = [s for s in data.sources if s not in SOURCES]
    if unknown:
        from app.errors import ValidationFailed
        raise ValidationFailed(f"Неизвестные источники: {', '.join(unknown)}")
    cfg = await get_parser_settings(session)
    cfg.interval_minutes = data.interval_minutes
    cfg.depth_days = data.depth_days
    cfg.step_days = data.step_days
    cfg.sources = list(dict.fromkeys(data.sources))
    cfg.routes = data.routes
    if data.enabled is not None:
        cfg.enabled = data.enabled
    cfg.updated_at = utcnow()
    session.add(ParserLog(level="INFO", message="Настройки парсера изменены администратором"))
    await session.commit()
    return await _parser_status(session)


@router.post("/parser/start", response_model=ParserStatusOut, summary="Парсер: запустить")
async def parser_start(schedule: bool = Query(True, description="Также включить запуск по расписанию"),
                       session: AsyncSession = Depends(get_session)):
    """Запускает сбор немедленно и (по умолчанию) включает расписание."""
    await parser_manager.start("manual")
    if schedule:
        cfg = await get_parser_settings(session)
        cfg.enabled = True
        await session.commit()
    return await _parser_status(session)


@router.post("/parser/stop", response_model=ParserStatusOut, summary="Парсер: остановить")
async def parser_stop(session: AsyncSession = Depends(get_session)):
    """Останавливает текущий сбор (собранные данные сохраняются) и выключает расписание."""
    cfg = await get_parser_settings(session)
    cfg.enabled = False
    session.add(ParserLog(level="INFO", message="Сбор данных остановлен администратором, расписание выключено"))
    await session.commit()
    await parser_manager.stop()
    return await _parser_status(session)


@router.get("/parser/runs", response_model=List[ParserRunOut], summary="Парсер: история запусков")
async def parser_runs(limit: int = Query(20, ge=1, le=200), session: AsyncSession = Depends(get_session)):
    return (await session.scalars(select(ParserRun).order_by(ParserRun.run_id.desc()).limit(limit))).all()


@router.get("/parser/logs", response_model=Page[ParserLogOut], summary="Журнал парсера")
async def parser_logs(
    level: Optional[str] = Query(None, pattern="^(INFO|WARNING|ERROR)$"),
    run_id: Optional[int] = None,
    date_from: Optional[dt.date] = None, date_to: Optional[dt.date] = None,
    q: Optional[str] = Query(None, description="Поиск по тексту сообщения"),
    limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_session),
):
    stmt = select(ParserLog)
    if level:
        stmt = stmt.where(ParserLog.level == level)
    if run_id:
        stmt = stmt.where(ParserLog.run_id == run_id)
    if date_from:
        stmt = stmt.where(func.date(ParserLog.created_at) >= date_from)
    if date_to:
        stmt = stmt.where(func.date(ParserLog.created_at) <= date_to)
    if q:
        stmt = stmt.where(ParserLog.message.ilike(f"%{q}%"))
    total = await session.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = (await session.scalars(stmt.order_by(ParserLog.log_id.desc()).limit(limit).offset(offset))).all()
    return Page[ParserLogOut](total=int(total or 0), items=[ParserLogOut.model_validate(r) for r in rows])


# -----------------------------------------------------------------------------
#  Резервные копии
# -----------------------------------------------------------------------------
@router.get("/backups", response_model=List[BackupOut], summary="Резервные копии: список")
async def list_backups():
    return backup_service.list_backups()


@router.post("/backups", response_model=BackupOut, status_code=status.HTTP_201_CREATED,
             summary="Резервные копии: создать")
async def create_backup():
    return await backup_service.create_backup(automatic=False)


@router.get("/backups/{name}/download", summary="Резервные копии: скачать файл")
async def download_backup(name: str):
    path = backup_service.backup_path(name)
    return FileResponse(path, filename=name, media_type="application/octet-stream")


@router.post("/backups/{name}/restore", response_model=MessageOut, summary="Резервные копии: восстановить БД")
async def restore_backup(name: str, session: AsyncSession = Depends(get_session)):
    """Восстанавливает БД из копии. Сбор данных парсером на это время останавливается."""
    backup_service.backup_path(name)  # проверка имени до остановки парсера
    await parser_manager.stop(timeout=10)
    # сессия проверки прав удерживает блокировки таблиц — освобождаем соединение
    await session.close()
    return MessageOut(message=await backup_service.restore_backup(name))


@router.delete("/backups/{name}", response_model=MessageOut, summary="Резервные копии: удалить")
async def delete_backup(name: str):
    backup_service.delete_backup(name)
    return MessageOut(message="Резервная копия удалена")


# -----------------------------------------------------------------------------
#  Отчёты
# -----------------------------------------------------------------------------
@router.get("/reports/sales", response_model=ReportOut, summary="Отчёт о продажах")
async def report_sales(date_from: Optional[dt.date] = None, date_to: Optional[dt.date] = None,
                       group: str = Query("day", pattern="^(day|week|month)$"),
                       session: AsyncSession = Depends(get_session)):
    return await reports_service.sales_report(session, date_from, date_to, group)


@router.get("/reports/flight-load", response_model=ReportOut, summary="Отчёт о загрузке рейсов")
async def report_load(date_from: Optional[dt.date] = None, date_to: Optional[dt.date] = None,
                      aircompany_id: Optional[int] = None, only_booked: bool = False,
                      session: AsyncSession = Depends(get_session)):
    return await reports_service.flight_load_report(session, date_from, date_to, aircompany_id, only_booked)


@router.get("/reports/airline-revenue", response_model=ReportOut, summary="Отчёт о доходах авиакомпаний")
async def report_revenue(date_from: Optional[dt.date] = None, date_to: Optional[dt.date] = None,
                         session: AsyncSession = Depends(get_session)):
    return await reports_service.airline_revenue_report(session, date_from, date_to)


@router.get("/reports/routes", response_model=ReportOut, summary="Отчёт о популярности маршрутов")
async def report_routes(date_from: Optional[dt.date] = None, date_to: Optional[dt.date] = None,
                        session: AsyncSession = Depends(get_session)):
    return await reports_service.routes_report(session, date_from, date_to)
