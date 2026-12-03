"""
Общие правила контроля вводимой информации (ТЗ п. 4.2.1).

Функции возвращают нормализованное значение или возбуждают ``ValueError``
с сообщением на русском языке; используются в валидаторах Pydantic-схем.
"""
import datetime as dt
import re
from typing import Optional

_NAME_RE = re.compile(r"^[A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё' .\-]{0,99}$")
_PHONE_RE = re.compile(r"^\+?[0-9][0-9\-\s()]{6,18}$")
_NATIONALITY_RE = re.compile(r"^[A-Z]{2}$")
_FOREIGN_PASSPORT_RE = re.compile(r"^[A-Z0-9]{5,20}$")
_AIRLINE_IATA_RE = re.compile(r"^[A-Z0-9]{2}$")
_AIRPORT_IATA_RE = re.compile(r"^[A-Z]{3}$")
_FLIGHT_NUMBER_RE = re.compile(r"^[A-Z0-9]{2}\d{1,4}[A-Z]?$")
_SEATMAP_RE = re.compile(r"^[1-4](-[1-4]){0,3}$")
_SEAT_RE = re.compile(r"^\d{1,3}[A-HJ-L]$")


def person_name(value: str) -> str:
    """Имя/фамилия: буквы латиницы или кириллицы, пробел, дефис, апостроф."""
    value = " ".join(value.split())
    if not _NAME_RE.match(value):
        raise ValueError("допустимы только буквы, пробел, дефис и апостроф")
    return value


def phone(value: Optional[str]) -> Optional[str]:
    """Номер телефона в международном формате (необязательный)."""
    if value is None or not value.strip():
        return None
    value = value.strip()
    if not _PHONE_RE.match(value):
        raise ValueError("неверный формат телефона, пример: +7 900 123-45-67")
    return value


def nationality(value: str) -> str:
    """Гражданство — двухбуквенный код страны ISO 3166-1 alpha-2."""
    value = value.strip().upper()
    if not _NATIONALITY_RE.match(value):
        raise ValueError("укажите двухбуквенный код страны ISO 3166-1, например RU")
    return value


def birth_date(value: dt.date, min_age: int = 0, max_age: int = 120) -> dt.date:
    """Дата рождения: не в будущем и в разумном диапазоне возраста."""
    today = dt.date.today()
    if value > today:
        raise ValueError("дата рождения не может быть в будущем")
    age = today.year - value.year - ((today.month, today.day) < (value.month, value.day))
    if age > max_age:
        raise ValueError("некорректная дата рождения")
    if age < min_age:
        raise ValueError(f"возраст должен быть не менее {min_age} лет")
    return value


def passport_number(value: str, nationality_code: Optional[str]) -> str:
    """
    Номер паспорта. Для граждан РФ: 10 цифр (серия и номер внутреннего
    паспорта) или 9 цифр (заграничный паспорт); пробелы игнорируются.
    Для иностранных граждан: 5–20 латинских букв и цифр.
    """
    normalized = re.sub(r"[\s\-№]", "", value).upper()
    if nationality_code == "RU":
        if not (normalized.isdigit() and len(normalized) in (9, 10)):
            raise ValueError("для граждан РФ укажите серию и номер паспорта: 10 цифр (или 9 — для загранпаспорта)")
    elif not _FOREIGN_PASSPORT_RE.match(normalized):
        raise ValueError("номер паспорта: 5–20 латинских букв и цифр")
    return normalized


def airline_iata(value: str) -> str:
    """Двухсимвольный IATA-код авиакомпании."""
    value = value.strip().upper()
    if not _AIRLINE_IATA_RE.match(value):
        raise ValueError("IATA-код авиакомпании — 2 латинские буквы/цифры")
    return value


def airport_iata(value: str) -> str:
    """Трёхбуквенный IATA-код аэропорта."""
    value = value.strip().upper()
    if not _AIRPORT_IATA_RE.match(value):
        raise ValueError("IATA-код аэропорта — 3 латинские буквы")
    return value


def flight_number(value: str) -> str:
    """Номер рейса: код перевозчика + 1–4 цифры, например SU1402."""
    value = value.replace(" ", "").upper()
    if not _FLIGHT_NUMBER_RE.match(value):
        raise ValueError("номер рейса в формате SU1402")
    return value


def seatmap(value: str) -> str:
    """Схема рассадки ряда, например 3-3 или 2-4-2."""
    value = value.strip()
    if not _SEATMAP_RE.match(value):
        raise ValueError("схема рассадки в формате 3-3, 2-4-2, 3-4-3")
    if sum(int(x) for x in value.split("-")) > 10:
        raise ValueError("в ряду не может быть более 10 кресел")
    return value


def seat_number(value: str) -> str:
    """Номер места: ряд и буква, например 14A."""
    value = value.strip().upper()
    if not _SEAT_RE.match(value):
        raise ValueError(f"неверный номер места «{value}»")
    return value


def currency_code(value: str) -> str:
    """Код валюты ISO 4217."""
    value = value.strip().upper()
    if not re.match(r"^[A-Z]{3}$", value):
        raise ValueError("код валюты ISO 4217, например RUB")
    return value
