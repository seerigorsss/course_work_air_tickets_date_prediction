"""Регистрация и аутентификация покупателей и администраторов."""
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import ConflictError, UnauthorizedError
from app.models import AdminUser, Buyer
from app.schemas.auth import BuyerRegister, TokenOut
from app.security import create_access_token, hash_password, verify_password


async def register_buyer(session: AsyncSession, data: BuyerRegister) -> Buyer:
    """
    Регистрирует покупателя. E-mail служит логином и должен быть уникален
    (ТЗ п. 4.2.1); уникальность дополнительно гарантирует ограничение БД.
    """
    exists = await session.scalar(select(func.count()).select_from(Buyer).where(Buyer.email == data.email))
    if exists:
        raise ConflictError("Пользователь с таким e-mail уже зарегистрирован", code="email_taken")
    buyer = Buyer(
        email=data.email,
        first_name=data.first_name,
        last_name=data.last_name,
        date_of_birth=data.date_of_birth,
        nationality=data.nationality,
        phone=data.phone,
        password_hash=hash_password(data.password),
    )
    session.add(buyer)
    try:
        await session.commit()
    except IntegrityError:  # гонка двух одновременных регистраций
        await session.rollback()
        raise ConflictError("Пользователь с таким e-mail уже зарегистрирован", code="email_taken")
    await session.refresh(buyer)
    return buyer


async def login_buyer(session: AsyncSession, email: str, password: str) -> TokenOut:
    """Проверяет e-mail и пароль покупателя и выдаёт токен."""
    buyer = await session.scalar(select(Buyer).where(Buyer.email == email.lower()))
    if buyer is None or not verify_password(password, buyer.password_hash):
        raise UnauthorizedError("Неверный e-mail или пароль")
    return TokenOut(
        access_token=create_access_token(buyer.buyer_id, "buyer"),
        role="buyer",
        display_name=f"{buyer.first_name} {buyer.last_name}",
    )


async def login_admin(session: AsyncSession, login: str, password: str) -> TokenOut:
    """Проверяет учётные данные администратора и выдаёт токен."""
    admin = await session.scalar(select(AdminUser).where(AdminUser.login == login))
    if admin is None or not verify_password(password, admin.password_hash):
        raise UnauthorizedError("Неверный логин или пароль администратора")
    return TokenOut(
        access_token=create_access_token(admin.admin_id, "admin"),
        role="admin",
        display_name=admin.full_name,
    )


async def ensure_admin(session: AsyncSession, login: str, password: str, full_name: str) -> AdminUser:
    """Создаёт администратора или обновляет пароль существующего."""
    admin = await session.scalar(select(AdminUser).where(AdminUser.login == login))
    if admin is None:
        admin = AdminUser(login=login, full_name=full_name, password_hash=hash_password(password))
        session.add(admin)
    else:
        admin.password_hash = hash_password(password)
        admin.full_name = full_name
    await session.commit()
    return admin
