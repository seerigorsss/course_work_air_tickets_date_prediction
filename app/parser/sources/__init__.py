"""Реестр источников данных о ценах."""
from typing import Dict

from app.parser.sources.base import PriceQuote, PriceSource, SourceError
from app.parser.sources.demo import DemoSource
from app.parser.sources.travelpayouts import TravelpayoutsSource

#: Все поддерживаемые источники по имени.
SOURCES: Dict[str, PriceSource] = {s.name: s for s in (DemoSource(), TravelpayoutsSource())}

__all__ = ["SOURCES", "PriceQuote", "PriceSource", "SourceError"]
