"""Интерфейс источника данных о ценах для парсера."""
import datetime as dt
from abc import ABC, abstractmethod
from dataclasses import dataclass
from decimal import Decimal
from typing import List, Optional

import httpx


@dataclass
class PriceQuote:
    """Предложение (цена билета), полученное из внешнего источника."""

    carrier: str
    price: Decimal
    currency: str = "RUB"
    flight_number: Optional[str] = None
    class_type: str = "Economy"


class SourceError(Exception):
    """Ошибка обращения к источнику (сеть, HTTP-статус, формат ответа)."""

    def __init__(self, message: str, http_status: Optional[int] = None, retryable: bool = True):
        super().__init__(message)
        self.message = message
        self.http_status = http_status
        self.retryable = retryable


class PriceSource(ABC):
    """Источник цен. Взаимодействие — HTTP/HTTPS, формат обмена — JSON (ТЗ п. 4.5.3)."""

    #: Уникальное имя источника (сохраняется в price_observation.source).
    name: str = ""
    #: Человекочитаемое описание.
    title: str = ""

    def is_configured(self) -> bool:
        """Готов ли источник к работе (например, задан ли API-токен)."""
        return True

    @abstractmethod
    async def fetch(
        self, client: httpx.AsyncClient, origin: str, destination: str, departure_date: dt.date
    ) -> List[PriceQuote]:
        """Запрашивает цены на рейсы ``origin → destination`` с вылетом в ``departure_date``."""

    @staticmethod
    def parse_json(response: httpx.Response) -> dict:
        """Проверяет HTTP-статус и разбирает JSON-ответ."""
        if response.status_code >= 500:
            raise SourceError(f"Источник недоступен (HTTP {response.status_code})", response.status_code)
        if response.status_code == 429:
            raise SourceError("Превышен лимит запросов к источнику (HTTP 429)", 429)
        if response.status_code >= 400:
            raise SourceError(f"Ошибка запроса (HTTP {response.status_code}): {response.text[:200]}",
                              response.status_code, retryable=False)
        try:
            data = response.json()
        except ValueError:
            raise SourceError("Ответ источника не является корректным JSON", response.status_code, retryable=False)
        if not isinstance(data, dict):
            raise SourceError("Неожиданный формат ответа источника", response.status_code, retryable=False)
        return data
