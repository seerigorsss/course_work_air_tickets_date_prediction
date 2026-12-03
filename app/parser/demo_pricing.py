"""
Модель ценообразования демонстрационного источника цен.

Используется встроенным «внешним» API ``/mock-provider`` и генератором
исторических данных. Цена билета на конкретный рейс зависит от:

  * базового уровня — самого дешёвого эконом-тарифа авиакомпании (в рублях);
  * профиля рейса — у каждого номера рейса свой уровень цены и своя форма
    зависимости от количества дней до вылета (детерминированно по номеру);
  * дня недели и сезона даты вылета;
  * спроса на конкретный вылет — уровень цены каждого вылета по мере
    приближения даты постепенно и случайно отклоняется от типичного
    (случайное блуждание, у разных вылетов к дню вылета в среднем ±8 %);
  * небольшого детерминированного «шума» (±5 %, независимого для каждого дня наблюдения).

Форма зависимости от дней до вылета типична для рынка: дорого в последние
дни, минимум за несколько недель (у разных рейсов — за 4–8 недель),
умеренное удорожание при покупке задолго до вылета.
"""
import datetime as dt
import hashlib
import math
import zlib
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Расстояние по дуге большого круга, км."""
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _unit(*parts) -> float:
    """Детерминированное псевдослучайное число из [0, 1) по набору значений (параметры рейса)."""
    key = "|".join(str(p) for p in parts).encode("utf-8")
    return zlib.crc32(key) / 4294967296.0


def _random_unit(*parts) -> float:
    """
    Детерминированное псевдослучайное число из [0, 1) для шума и спроса.

    Используется хеш BLAKE2b, а не CRC32: у CRC32 значения для близких ключей
    (соседние даты наблюдения, соседние узлы) связаны линейно, поэтому «шум»
    в разные дни и приращения спроса оказывались бы зависимыми.
    """
    key = "|".join(str(p) for p in parts).encode("utf-8")
    return int.from_bytes(hashlib.blake2b(key, digest_size=8).digest(), "big") / 18446744073709551616.0


@dataclass(frozen=True)
class FlightProfile:
    """Ценовой профиль рейса (номер рейса → параметры кривой)."""

    #: Уровень цены рейса относительно базового тарифа авиакомпании.
    level: float
    #: За сколько дней до вылета цена минимальна (центр «выгодного окна»).
    sweet_spot: int
    #: Сила удорожания в последние дни перед вылетом.
    late_surge: float
    #: Скорость удорожания при покупке задолго до вылета (в день).
    early_slope: float


@lru_cache(maxsize=4096)
def flight_profile(flight_number: str) -> FlightProfile:
    """Профиль рейса, однозначно определяемый его номером."""
    return FlightProfile(
        level=0.96 + 0.16 * _unit("level", flight_number),
        sweet_spot=30 + int(26 * _unit("sweet", flight_number)),
        late_surge=0.70 + 0.45 * _unit("late", flight_number),
        early_slope=0.0028 + 0.0020 * _unit("early", flight_number),
    )


def days_curve(days_before: int, sweet_spot: int = 40, late_surge: float = 0.9,
               early_slope: float = 0.0035) -> float:
    """Множитель цены в зависимости от количества дней до вылета."""
    d = max(0, days_before)
    last_minute = late_surge * math.exp(-d / 6)
    approaching = 0.25 * math.exp(-d / 25)
    early = early_slope * max(0, d - (sweet_spot + 10))
    dip = -0.08 * math.exp(-((d - sweet_spot) / 12) ** 2)
    return 1 + last_minute + approaching + early + dip


def season_factor(day: dt.date) -> float:
    """Сезонность: новогодние праздники и лето дороже."""
    if (day.month == 12 and day.day >= 20) or (day.month == 1 and day.day <= 10):
        return 1.25
    if day.month in (6, 7, 8):
        return 1.15
    return 1.0


def weekday_factor(day: dt.date) -> float:
    """Пятница и воскресенье дороже, вторник и среда дешевле."""
    return {4: 1.10, 6: 1.08, 1: 0.95, 2: 0.95}.get(day.weekday(), 1.0)


#: Спрос на вылет: узлы случайного блуждания через DEMAND_STEP дней в пределах DEMAND_HORIZON дней.
DEMAND_HORIZON = 120
DEMAND_STEP = 6
DEMAND_STEP_SD = 0.018


@lru_cache(maxsize=65536)
def _demand_path(flight_number: str, departure_date: dt.date) -> tuple:
    """Значения отклонения (логарифм) в узлах: за 120, 114, …, 0 дней до вылета."""
    values, total = [0.0], 0.0
    for k in range(1, DEMAND_HORIZON // DEMAND_STEP + 1):
        total += (2 * _random_unit("demand", flight_number, departure_date, k) - 1) * math.sqrt(3) * DEMAND_STEP_SD
        values.append(total)
    return tuple(values)


def demand_factor(flight_number: str, departure_date: dt.date, days_before: int) -> float:
    """Множитель спроса на вылет за ``days_before`` дней (1 — типичный уровень)."""
    if days_before >= DEMAND_HORIZON:
        return 1.0
    path = _demand_path(flight_number, departure_date)
    pos = (DEMAND_HORIZON - max(0, days_before)) / DEMAND_STEP
    k = int(pos)
    value = path[-1] if k + 1 >= len(path) else path[k] + (path[k + 1] - path[k]) * (pos - k)
    return math.exp(value)


def demo_flight_price(base_rub: float, flight_number: str, departure_date: dt.date,
                      observed_on: dt.date) -> Decimal:
    """
    Цена эконом-билета (руб.) на рейс ``flight_number`` с вылетом
    ``departure_date`` по состоянию на дату ``observed_on``.

    :param base_rub: самый дешёвый эконом-тариф авиакомпании с налогами, руб.
    """
    profile = flight_profile(flight_number)
    days_before = (departure_date - observed_on).days
    factor = (
        profile.level
        * days_curve(days_before, profile.sweet_spot, profile.late_surge, profile.early_slope)
        * season_factor(departure_date)
        * weekday_factor(departure_date)
        * demand_factor(flight_number, departure_date, days_before)
    )
    noise = 0.95 + 0.10 * _random_unit("noise", flight_number, departure_date, observed_on)
    price = float(base_rub) * factor * noise
    return Decimal(max(10, int(round(price / 10.0)) * 10))
