"""
Конфигурация приложения.

Все параметры читаются из переменных окружения или файла ``.env``
в корне проекта (см. ``.env.example``). Значения по умолчанию подобраны
так, чтобы система запускалась на локальной машине без дополнительной
настройки (ТЗ п. 4.6.2).
"""
from functools import lru_cache
from pathlib import Path
from typing import Optional

from pydantic_settings import BaseSettings, SettingsConfigDict

#: Корневой каталог проекта (родитель пакета ``app``).
BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Параметры работы системы."""

    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"), env_file_encoding="utf-8", extra="ignore"
    )

    # --- Общие ---------------------------------------------------------------
    app_name: str = "АвиаПрогноз — система бронирования авиабилетов"
    #: Базовый URL, по которому доступен сервер (нужен парсеру для обращения
    #: к встроенному демонстрационному источнику цен).
    app_base_url: str = "http://127.0.0.1:8000"

    # --- База данных ---------------------------------------------------------
    database_url: str = "postgresql+asyncpg://postgres:postgres@127.0.0.1:5432/airtickets"
    db_echo: bool = False

    # --- Безопасность --------------------------------------------------------
    secret_key: str = "airtickets-dev-secret-key-change-me-in-production-0001"
    access_token_expire_minutes: int = 12 * 60
    jwt_algorithm: str = "HS256"

    # --- Бронирование --------------------------------------------------------
    #: Срок действия неоплаченного бронирования, минут (ТЗ п. 4.2.4).
    booking_ttl_minutes: int = 30
    #: Минимальное и максимальное время стыковки при поиске с пересадками.
    min_connection_minutes: int = 60
    max_connection_hours: int = 24
    #: Минимальный возраст покупателя при регистрации, лет.
    min_buyer_age: int = 14

    # --- Фоновые задачи ------------------------------------------------------
    background_tasks_enabled: bool = True
    #: Период проверки просроченных бронирований, секунд.
    expire_check_seconds: int = 60

    # --- Резервное копирование ----------------------------------------------
    backup_dir: str = str(BASE_DIR / "backups")
    #: Автоматическое резервное копирование (не реже 1 раза в сутки, п. 4.2.3).
    auto_backup_enabled: bool = True
    auto_backup_hours: int = 24
    #: Сколько последних автоматических копий хранить.
    backup_keep: int = 14
    #: Каталог с утилитами pg_dump / pg_restore (если их нет в PATH).
    pg_bin_dir: str = ""

    # --- Парсер цен ----------------------------------------------------------
    #: URL встроенного демонстрационного источника (по умолчанию — этот же сервер).
    demo_provider_url: Optional[str] = None
    #: Доля искусственных сбоев демо-источника (для проверки логирования ошибок).
    demo_provider_failure_rate: float = 0.03
    #: Токен Travelpayouts (Aviasales Data API). Пустой — источник отключён.
    travelpayouts_token: str = ""
    travelpayouts_url: str = "https://api.travelpayouts.com/aviasales/v3/prices_for_dates"
    parser_http_timeout: float = 10.0
    parser_retries: int = 2

    @property
    def demo_provider_base(self) -> str:
        """Адрес демонстрационного источника цен."""
        return (self.demo_provider_url or f"{self.app_base_url.rstrip('/')}/mock-provider").rstrip("/")


@lru_cache()
def get_settings() -> Settings:
    """Возвращает единственный экземпляр настроек (кешируется)."""
    return Settings()
