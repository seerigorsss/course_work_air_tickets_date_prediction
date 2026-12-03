"""
Зависимости FastAPI: сессия БД и текущий пользователь.

Разграничение прав доступа (ТЗ п. 4.6.5): функции покупателя доступны
только с токеном роли ``buyer``, административные — с токеном ``admin``.
"""
from typing import Optional, Tuple

import jwt
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_session
from app.errors import ForbiddenError, UnauthorizedError
from app.models import AdminUser, Buyer
from app.security import decode_access_token

_bearer = HTTPBearer(auto_error=False, description="JWT-токен, полученный при входе")

#: Псевдоним зависимости сессии БД.
DbSession = Depends(get_session)


def _parse_token(credentials: Optional[HTTPAuthorizationCredentials]) -> Tuple[int, str]:
    """Возвращает (id, роль) из токена или возбуждает ошибку 401."""
    if credentials is None or not credentials.credentials:
        raise UnauthorizedError("Требуется вход в систему")
    try:
        payload = decode_access_token(credentials.credentials)
        return int(payload["sub"]), str(payload["role"])
    except (jwt.PyJWTError, KeyError, ValueError):
        raise UnauthorizedError("Сессия истекла или токен недействителен. Войдите снова")


async def get_current_buyer(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer),
    session: AsyncSession = Depends(get_session),
) -> Buyer:
    """Текущий покупатель (роль ``buyer``)."""
    user_id, role = _parse_token(credentials)
    if role != "buyer":
        raise ForbiddenError("Функция доступна только покупателю")
    buyer = await session.get(Buyer, user_id)
    if buyer is None:
        raise UnauthorizedError("Пользователь не найден. Войдите снова")
    return buyer


async def get_current_admin(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer),
    session: AsyncSession = Depends(get_session),
) -> AdminUser:
    """Текущий администратор (роль ``admin``)."""
    user_id, role = _parse_token(credentials)
    if role != "admin":
        raise ForbiddenError("Функция доступна только администратору")
    admin = await session.get(AdminUser, user_id)
    if admin is None:
        raise UnauthorizedError("Администратор не найден. Войдите снова")
    return admin
