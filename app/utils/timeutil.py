"""Работа с часовыми поясами аэропортов."""
import datetime as dt
from functools import lru_cache

try:  # Python 3.9+: стандартный модуль; на Windows база берётся из пакета tzdata
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
except ImportError:  # pragma: no cover - для Python < 3.9 не поддерживается
    raise


@lru_cache(maxsize=256)
def get_zone(name: str) -> dt.tzinfo:
    """Возвращает объект часового пояса по имени IANA (UTC, если имя неизвестно)."""
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return dt.timezone.utc


def local_to_utc(local: dt.datetime, tz_name: str) -> dt.datetime:
    """Переводит «наивное» местное время аэропорта в момент времени UTC."""
    return local.replace(tzinfo=get_zone(tz_name)).astimezone(dt.timezone.utc)


def utc_to_local(moment: dt.datetime, tz_name: str) -> dt.datetime:
    """Переводит момент времени в «наивное» местное время аэропорта."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=dt.timezone.utc)
    return moment.astimezone(get_zone(tz_name)).replace(tzinfo=None)


def utcnow() -> dt.datetime:
    """Текущий момент времени (UTC, с часовым поясом)."""
    return dt.datetime.now(dt.timezone.utc)


def is_valid_timezone(name: str) -> bool:
    """Проверяет, что строка — существующий часовой пояс IANA."""
    try:
        ZoneInfo(name)
        return True
    except (ZoneInfoNotFoundError, ValueError):
        return False
