"""
Источник цен Travelpayouts (Aviasales Data API, метод ``prices_for_dates``).

Для работы требуется API-токен партнёрской программы Travelpayouts,
задаётся переменной окружения ``TRAVELPAYOUTS_TOKEN``. Без токена
источник считается ненастроенным и не используется.
"""
import datetime as dt
from decimal import Decimal, InvalidOperation
from typing import List

import httpx

from app.config import get_settings
from app.parser.sources.base import PriceQuote, PriceSource, SourceError


class TravelpayoutsSource(PriceSource):
    name = "travelpayouts"
    title = "Travelpayouts / Aviasales Data API"

    def is_configured(self) -> bool:
        return bool(get_settings().travelpayouts_token)

    async def fetch(self, client: httpx.AsyncClient, origin: str, destination: str,
                    departure_date: dt.date) -> List[PriceQuote]:
        settings = get_settings()
        if not settings.travelpayouts_token:
            raise SourceError("Не задан токен TRAVELPAYOUTS_TOKEN", retryable=False)
        params = {
            "origin": origin,
            "destination": destination,
            "departure_at": departure_date.isoformat(),
            "one_way": "true",
            "direct": "false",
            "currency": "rub",
            "sorting": "price",
            "limit": 30,
            "token": settings.travelpayouts_token,
        }
        try:
            response = await client.get(settings.travelpayouts_url, params=params,
                                        headers={"Accept-Encoding": "gzip"})
        except httpx.HTTPError as exc:
            raise SourceError(f"Сетевая ошибка: {exc.__class__.__name__}: {exc}")
        data = self.parse_json(response)
        if data.get("success") is False:
            raise SourceError(f"API вернул ошибку: {data.get('error', 'неизвестно')}", response.status_code,
                              retryable=False)
        currency = str(data.get("currency", "rub")).upper()
        quotes = []
        for item in data.get("data", []) or []:
            try:
                # берём только предложения на запрошенную дату
                if not str(item.get("departure_at", "")).startswith(departure_date.isoformat()):
                    continue
                carrier = str(item.get("airline", ""))[:3]
                number = item.get("flight_number")
                quotes.append(PriceQuote(
                    carrier=carrier,
                    price=Decimal(str(item["price"])),
                    currency=currency,
                    flight_number=f"{carrier}{number}"[:10] if number else None,
                ))
            except (KeyError, InvalidOperation, TypeError):
                continue
        return quotes
