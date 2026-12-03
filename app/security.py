"""
Хеширование паролей и выпуск JWT-токенов доступа.

Пароли хранятся в виде ``pbkdf2_sha256$<итерации>$<соль>$<хеш>`` —
используется только стандартная библиотека Python, что исключает
проблемы совместимости бинарных зависимостей при развёртывании.
"""
import base64
import datetime as dt
import hashlib
import hmac
import secrets
from typing import Any, Dict

import jwt

from app.config import get_settings

_ALGORITHM = "pbkdf2_sha256"
_ITERATIONS = 120_000


def hash_password(password: str) -> str:
    """Возвращает строку-хеш пароля со случайной солью."""
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _ITERATIONS)
    return "{}${}${}${}".format(
        _ALGORITHM,
        _ITERATIONS,
        base64.b64encode(salt).decode("ascii"),
        base64.b64encode(digest).decode("ascii"),
    )


def verify_password(password: str, stored: str) -> bool:
    """Проверяет пароль по сохранённому хешу (сравнение за постоянное время)."""
    try:
        algorithm, iterations, salt_b64, hash_b64 = stored.split("$")
        if algorithm != _ALGORITHM:
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(hash_b64)
    except (ValueError, TypeError):
        return False
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, int(iterations))
    return hmac.compare_digest(digest, expected)


def create_access_token(subject_id: int, role: str) -> str:
    """Выпускает JWT-токен для пользователя с ролью ``buyer`` или ``admin``."""
    settings = get_settings()
    now = dt.datetime.now(dt.timezone.utc)
    payload: Dict[str, Any] = {
        "sub": str(subject_id),
        "role": role,
        "iat": now,
        "exp": now + dt.timedelta(minutes=settings.access_token_expire_minutes),
    }
    return jwt.encode(payload, settings.secret_key, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str) -> Dict[str, Any]:
    """Декодирует и проверяет токен; при ошибке возбуждает ``jwt.PyJWTError``."""
    settings = get_settings()
    return jwt.decode(token, settings.secret_key, algorithms=[settings.jwt_algorithm])
