"""
Демонстрационный источник цен.

Обращается по HTTP к встроенному API ``/mock-provider/v1/prices``,
которое имитирует внешний агрегатор (включая случайные сбои). Позволяет
проверить работу парсера без регистрации во внешних сервисах.
"""
import datetime as dt
from decimal import Decimal, InvalidOperation
from typing import List

import httpx

from app.config import get_settings
from app.parser.sources.base import PriceQuote, PriceSource, SourceError


class DemoSource(PriceSource):
    name = "demo"
    title = "Демонстрационный источник (встроенный API)"

    async def fetch(self, client: httpx.AsyncClient, origin: str, destination: str,
                    departure_date: dt.date) -> List[PriceQuote]:
        url = f"{get_settings().demo_provider_base}/v1/prices"
        params = {"origin": origin, "destination": destination, "departure_date": departure_date.isoformat()}
        try:
            response = await client.get(url, params=params)
        except httpx.HTTPError as exc:
            raise SourceError(f"Сетевая ошибка: {exc.__class__.__name__}: {exc}")
        data = self.parse_json(response)
        if not data.get("success"):
            raise SourceError(f"Источник вернул ошибку: {data.get('error', 'неизвестно')}", response.status_code,
                              retryable=False)
        quotes = []
        for item in data.get("data", []):
            try:
                quotes.append(PriceQuote(
                    carrier=str(item["carrier"])[:3],
                    price=Decimal(str(item["price"])),
                    currency=str(data.get("currency", "RUB"))[:3].upper(),
                    flight_number=item.get("flight_number"),
                    class_type=item.get("class", "Economy"),
                ))
            except (KeyError, InvalidOperation, TypeError):
                continue  # пропускаем некорректные записи
        return quotes
