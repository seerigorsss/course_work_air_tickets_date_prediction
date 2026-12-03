"""
Аналитические отчёты администратора (ТЗ п. 4.1.1.2): продажи, загрузка
рейсов, доходы авиакомпаний, популярность маршрутов.

Запросы основаны на запросах 2, 5 и 6 курсовой работы по БД; суммы
в разных валютах приводятся к рублям по таблице ``currency_rate``.
Учитываются только билеты подтверждённых (оплаченных) бронирований.
"""
import datetime as dt
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import ValidationFailed


class ReportColumn(BaseModel):
    key: str
    title: str


class ReportOut(BaseModel):
    """Табличный отчёт: заголовок, колонки, строки и итоги."""

    title: str
    period: str
    columns: List[ReportColumn]
    rows: List[Dict[str, Any]]
    totals: Dict[str, Any] = {}


_SALES_SQL = text(
    """
    SELECT date_trunc(CAST(:grp AS text), br.booking_datetime)::date             AS period,
           COUNT(*)                                                             AS bookings,
           COUNT(*) FILTER (WHERE br.booking_status = 'confirmed')              AS confirmed,
           COUNT(*) FILTER (WHERE br.booking_status = 'pending')                AS pending,
           COUNT(*) FILTER (WHERE br.booking_status = 'cancelled')              AS cancelled,
           COALESCE(SUM(t.cnt) FILTER (WHERE br.booking_status = 'confirmed'), 0) AS tickets_sold,
           COALESCE(SUM(p.amount) FILTER (WHERE p.payment_status = 'success'), 0) AS revenue_rub,
           COALESCE(SUM(p.amount) FILTER (WHERE p.payment_status = 'refunded'), 0) AS refunded_rub
      FROM booking_route br
      LEFT JOIN (SELECT booking_route_id, COUNT(*) AS cnt FROM ticket GROUP BY booking_route_id) t
             ON t.booking_route_id = br.booking_route_id
      LEFT JOIN payment p ON p.booking_route_id = br.booking_route_id
     WHERE br.booking_datetime::date BETWEEN :date_from AND :date_to
     GROUP BY 1
     ORDER BY 1
    """
)

_LOAD_SQL = text(
    """
    SELECT a.name                                              AS airline,
           f.flight_number,
           f.departure_date,
           s.iata_code || ' → ' || d.iata_code                 AS route,
           ac.model                                            AS aircraft,
           ac.total_capacity                                   AS capacity,
           f.booked_seats,
           ROUND(f.booked_seats * 100.0 / ac.total_capacity, 1) AS load_percent,
           CASE
               WHEN f.booked_seats >= ac.total_capacity                  THEN 'Мест нет'
               WHEN f.booked_seats * 100.0 / ac.total_capacity >= 90     THEN 'Почти заполнен'
               WHEN f.booked_seats * 100.0 / ac.total_capacity >= 50     THEN 'Заполнен наполовину'
               ELSE 'Доступен'
           END                                                 AS seat_status,
           RANK() OVER (PARTITION BY ac.aircompany_id
                        ORDER BY f.booked_seats * 1.0 / ac.total_capacity DESC) AS load_rank
      FROM flight f
      JOIN aircraft   ac ON ac.aircraft_id   = f.aircraft_id
      JOIN aircompany a  ON a.aircompany_id  = ac.aircompany_id
      JOIN airport    s  ON s.airport_id     = f.source_airport_id
      JOIN airport    d  ON d.airport_id     = f.dest_airport_id
     WHERE f.departure_date BETWEEN :date_from AND :date_to
       AND (CAST(:airline_id AS bigint) IS NULL OR a.aircompany_id = CAST(:airline_id AS bigint))
       AND (NOT :only_booked OR f.booked_seats > 0)
     ORDER BY a.name, load_rank, f.departure_date
     LIMIT 1000
    """
)

_REVENUE_SQL = text(
    """
    WITH monthly_revenue AS (
        SELECT a.aircompany_id,
               a.name                                         AS airline,
               date_trunc('month', t.date)                    AS sale_month,
               COUNT(t.ticket_id)                             AS tickets_sold,
               ROUND(SUM(t.total_price * COALESCE(cr.rate_to_rub, 1)), 2) AS revenue
          FROM ticket t
          JOIN booking_route br ON br.booking_route_id = t.booking_route_id
                               AND br.booking_status = 'confirmed'
          JOIN ticket_rate tr   ON tr.ticket_rate_id = t.ticket_rate_id
          LEFT JOIN currency_rate cr ON cr.currency = tr.currency
          JOIN flight f         ON f.flight_id = t.flight_id
          JOIN aircraft ac      ON ac.aircraft_id = f.aircraft_id
          JOIN aircompany a     ON a.aircompany_id = ac.aircompany_id
         WHERE t.date BETWEEN :date_from AND :date_to
         GROUP BY a.aircompany_id, a.name, date_trunc('month', t.date)
    )
    SELECT airline,
           TO_CHAR(sale_month, 'YYYY-MM')                                        AS month,
           tickets_sold,
           revenue                                                               AS revenue_rub,
           LAG(revenue) OVER w                                                   AS prev_month_rub,
           ROUND((revenue - LAG(revenue) OVER w) * 100.0
                 / NULLIF(LAG(revenue) OVER w, 0), 1)                            AS growth_pct,
           SUM(revenue) OVER (PARTITION BY aircompany_id ORDER BY sale_month
                              ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)  AS cumulative_rub
      FROM monthly_revenue
    WINDOW w AS (PARTITION BY aircompany_id ORDER BY sale_month)
     ORDER BY airline, sale_month
    """
)

_ROUTES_SQL = text(
    """
    WITH route_stats AS (
        SELECT s.iata_code AS from_iata, s.city AS from_city,
               d.iata_code AS to_iata,   d.city AS to_city,
               COUNT(DISTINCT f.flight_id)                                   AS flights_count,
               COUNT(t.ticket_id)                                            AS tickets_sold,
               ROUND(AVG(f.booked_seats * 100.0 / ac.total_capacity), 1)     AS avg_load_pct,
               ROUND(COALESCE(SUM(t.total_price * COALESCE(cr.rate_to_rub, 1)), 0), 2) AS revenue_rub,
               COUNT(t.ticket_id) FILTER (WHERE tr.class_type IN ('Business', 'First')) AS premium_tickets
          FROM flight f
          JOIN airport  s  ON s.airport_id  = f.source_airport_id
          JOIN airport  d  ON d.airport_id  = f.dest_airport_id
          JOIN aircraft ac ON ac.aircraft_id = f.aircraft_id
          LEFT JOIN ticket t ON t.flight_id = f.flight_id
               AND EXISTS (SELECT 1 FROM booking_route br
                            WHERE br.booking_route_id = t.booking_route_id
                              AND br.booking_status = 'confirmed')
          LEFT JOIN ticket_rate tr ON tr.ticket_rate_id = t.ticket_rate_id
          LEFT JOIN currency_rate cr ON cr.currency = tr.currency
         WHERE f.departure_date BETWEEN :date_from AND :date_to
         GROUP BY s.iata_code, s.city, d.iata_code, d.city
    )
    SELECT from_iata || ' → ' || to_iata                AS route,
           from_city || ' → ' || to_city                AS cities,
           flights_count, tickets_sold, avg_load_pct,
           CASE WHEN avg_load_pct < 50 THEN 'Низкая'
                WHEN avg_load_pct < 80 THEN 'Нормальная'
                ELSE 'Высокая' END                       AS load_category,
           revenue_rub, premium_tickets,
           DENSE_RANK() OVER (ORDER BY tickets_sold DESC) AS popularity_rank,
           DENSE_RANK() OVER (ORDER BY revenue_rub DESC)  AS revenue_rank
      FROM route_stats
     ORDER BY popularity_rank, route
     LIMIT 50
    """
)


def _period(date_from: Optional[dt.date], date_to: Optional[dt.date], default_days: int) -> Tuple[dt.date, dt.date]:
    today = dt.date.today()
    date_to = date_to or today
    date_from = date_from or (date_to - dt.timedelta(days=default_days))
    if date_from > date_to:
        raise ValidationFailed("Начало периода позже его окончания")
    return date_from, date_to


def _rows(result) -> List[Dict[str, Any]]:
    rows = []
    for r in result:
        row = {}
        for k, val in r._mapping.items():
            if isinstance(val, Decimal):
                val = float(val)
            elif isinstance(val, (dt.date, dt.datetime)):
                val = val.isoformat()
            row[k] = val
        rows.append(row)
    return rows


def _cols(*pairs: Tuple[str, str]) -> List[ReportColumn]:
    return [ReportColumn(key=k, title=t) for k, t in pairs]


def _fmt_period(a: dt.date, b: dt.date) -> str:
    return f"{a:%d.%m.%Y} — {b:%d.%m.%Y}"


async def sales_report(session: AsyncSession, date_from=None, date_to=None, group: str = "day") -> ReportOut:
    """Отчёт о продажах: бронирования, проданные билеты и выручка по периодам."""
    if group not in ("day", "week", "month"):
        raise ValidationFailed("Группировка: day, week или month")
    a, b = _period(date_from, date_to, 30)
    rows = _rows((await session.execute(_SALES_SQL, {"grp": group, "date_from": a, "date_to": b})).all())
    totals = {k: sum(r[k] for r in rows) for k in
              ("bookings", "confirmed", "pending", "cancelled", "tickets_sold", "revenue_rub", "refunded_rub")}
    return ReportOut(
        title="Отчёт о продажах", period=_fmt_period(a, b),
        columns=_cols(("period", "Период"), ("bookings", "Бронирований"), ("confirmed", "Подтверждено"),
                      ("pending", "Ожидают оплаты"), ("cancelled", "Отменено"), ("tickets_sold", "Продано билетов"),
                      ("revenue_rub", "Выручка, ₽"), ("refunded_rub", "Возвраты, ₽")),
        rows=rows, totals=totals,
    )


async def flight_load_report(session: AsyncSession, date_from=None, date_to=None,
                             airline_id: Optional[int] = None, only_booked: bool = False) -> ReportOut:
    """Отчёт о загрузке рейсов с рангом внутри авиакомпании."""
    a, b = _period(date_from, date_to, 30)
    rows = _rows((await session.execute(_LOAD_SQL, {
        "date_from": a, "date_to": b, "airline_id": airline_id, "only_booked": only_booked,
    })).all())
    totals = {
        "flights": len(rows),
        "booked_seats": sum(r["booked_seats"] for r in rows),
        "capacity": sum(r["capacity"] for r in rows),
    }
    totals["load_percent"] = round(totals["booked_seats"] * 100.0 / totals["capacity"], 1) if totals["capacity"] else 0
    return ReportOut(
        title="Загрузка рейсов", period=_fmt_period(a, b),
        columns=_cols(("airline", "Авиакомпания"), ("flight_number", "Рейс"), ("departure_date", "Дата"),
                      ("route", "Маршрут"), ("aircraft", "ВС"), ("capacity", "Мест"), ("booked_seats", "Продано"),
                      ("load_percent", "Загрузка, %"), ("seat_status", "Статус"), ("load_rank", "Ранг")),
        rows=rows, totals=totals,
    )


async def airline_revenue_report(session: AsyncSession, date_from=None, date_to=None) -> ReportOut:
    """Ежемесячные доходы авиакомпаний с динамикой и накопленным итогом."""
    a, b = _period(date_from, date_to, 365)
    rows = _rows((await session.execute(_REVENUE_SQL, {"date_from": a, "date_to": b})).all())
    return ReportOut(
        title="Доходы авиакомпаний", period=_fmt_period(a, b),
        columns=_cols(("airline", "Авиакомпания"), ("month", "Месяц"), ("tickets_sold", "Билетов"),
                      ("revenue_rub", "Доход, ₽"), ("prev_month_rub", "Пред. месяц, ₽"),
                      ("growth_pct", "Прирост, %"), ("cumulative_rub", "Нарастающий итог, ₽")),
        rows=rows,
        totals={"tickets_sold": sum(r["tickets_sold"] for r in rows),
                "revenue_rub": round(sum(r["revenue_rub"] for r in rows), 2)},
    )


async def routes_report(session: AsyncSession, date_from=None, date_to=None) -> ReportOut:
    """Популярность и загрузка маршрутов."""
    a, b = _period(date_from, date_to, 90)
    if date_to is None:
        b = a + dt.timedelta(days=180)
    rows = _rows((await session.execute(_ROUTES_SQL, {"date_from": a, "date_to": b})).all())
    return ReportOut(
        title="Популярность маршрутов", period=_fmt_period(a, b),
        columns=_cols(("route", "Маршрут"), ("cities", "Города"), ("flights_count", "Рейсов"),
                      ("tickets_sold", "Билетов"), ("avg_load_pct", "Ср. загрузка, %"),
                      ("load_category", "Загрузка"), ("revenue_rub", "Выручка, ₽"),
                      ("premium_tickets", "Бизнес/первый"), ("popularity_rank", "Ранг популярности"),
                      ("revenue_rank", "Ранг выручки")),
        rows=rows,
    )
