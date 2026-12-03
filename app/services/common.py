"""
Вспомогательные функции сервисного слоя: курсы валют, генерация
уникальных кодов (PNR, номера билетов и платежей), загрузка справочников.
"""
import datetime as dt
import secrets
from decimal import Decimal
from typing import Dict, List, Sequence

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import NotFoundError
from app.models import Airport, CurrencyRate

#: Алфавит PNR-кода без похожих символов (0/O, 1/I).
_PNR_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_TWO = Decimal("0.01")


# -----------------------------------------------------------------------------
#  Валюты
# -----------------------------------------------------------------------------
async def load_currency_rates(session: AsyncSession) -> Dict[str, Decimal]:
    """Возвращает словарь «валюта → курс к рублю»."""
    rows = await session.execute(select(CurrencyRate.currency, CurrencyRate.rate_to_rub))
    rates = {cur.strip(): rate for cur, rate in rows.all()}
    rates.setdefault("RUB", Decimal(1))
    return rates


def to_rub(amount: Decimal, currency: str, rates: Dict[str, Decimal]) -> Decimal:
    """Пересчитывает сумму в рубли по курсу (неизвестная валюта — как рубли)."""
    rate = rates.get(currency.strip().upper(), Decimal(1))
    return (Decimal(amount) * rate).quantize(_TWO)


# -----------------------------------------------------------------------------
#  Генерация кодов
# -----------------------------------------------------------------------------
def generate_pnr() -> str:
    """Шестисимвольный PNR-код бронирования, например ``K7QF3M``."""
    return "".join(secrets.choice(_PNR_ALPHABET) for _ in range(6))


def generate_route_code(origin: str, destination: str, departure: dt.date) -> str:
    """Код маршрута: ``<откуда><куда><ГГММДД>-<4 символа>``, например ``SVOLED261215-4F2K``."""
    suffix = "".join(secrets.choice(_PNR_ALPHABET) for _ in range(4))
    return f"{origin}{destination}{departure:%y%m%d}-{suffix}"[:20]


async def next_ticket_number(session: AsyncSession) -> str:
    """Номер электронного билета из 13 цифр (префикс 555 + номер из последовательности)."""
    value = await session.scalar(text("SELECT nextval('flights.ticket_number_seq')"))
    return f"555{int(value):010d}"


def generate_payment_number() -> str:
    """Уникальный номер транзакции оплаты."""
    return f"PAY{dt.datetime.now(dt.timezone.utc):%Y%m%d%H%M%S}{secrets.token_hex(4).upper()}"


# -----------------------------------------------------------------------------
#  Аэропорты и города
# -----------------------------------------------------------------------------
async def resolve_airports(session: AsyncSession, query: str) -> List[Airport]:
    """
    Находит аэропорты по IATA-коду аэропорта или по названию города.

    Возвращает все аэропорты города (например, «Москва» → SVO, DME, VKO).
    Возбуждает ``NotFoundError``, если такого города/аэропорта нет в БД
    (ТЗ п. 4.2.1 — проверка существования городов и аэропортов).
    """
    value = (query or "").strip()
    # Формат из подсказки интерфейса: «Москва (SVO)» → берём код в скобках
    if value.endswith(")") and "(" in value:
        value = value[value.rindex("(") + 1:-1].strip()
    if not value:
        raise NotFoundError("Не указан город или аэропорт")
    # Сравнение выполняется в Python (casefold), а не функциями lower()/ILIKE СУБД:
    # их работа с кириллицей зависит от локали базы (в локали C не работает).
    key = value.casefold()
    all_airports = (await session.scalars(select(Airport).order_by(Airport.iata_code))).all()
    airports = [a for a in all_airports if a.iata_code.casefold() == key or a.city.casefold() == key]
    if not airports:
        raise NotFoundError(f"Город или аэропорт «{query}» не найден в системе")
    # если совпал IATA-код аэропорта — используем только его
    exact = [a for a in airports if a.iata_code.upper() == value.upper()]
    return exact or airports


def describe_place(airports: Sequence[Airport]) -> str:
    """Человекочитаемое описание найденного пункта: город или «город (КОД)»."""
    if len(airports) == 1:
        return f"{airports[0].city} ({airports[0].iata_code})"
    return airports[0].city
