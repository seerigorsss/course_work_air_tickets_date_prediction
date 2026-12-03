"""API регистрации и аутентификации."""
from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_session
from app.deps import get_current_buyer
from app.models import Buyer
from app.schemas.auth import AdminLogin, BuyerLogin, BuyerOut, BuyerRegister, TokenOut
from app.services import auth_service

router = APIRouter(prefix="/api/auth", tags=["Аутентификация"])


@router.post("/register", response_model=TokenOut, status_code=status.HTTP_201_CREATED,
             summary="Регистрация покупателя")
async def register(data: BuyerRegister, session: AsyncSession = Depends(get_session)) -> TokenOut:
    """Регистрирует покупателя и сразу выполняет вход."""
    buyer = await auth_service.register_buyer(session, data)
    return await auth_service.login_buyer(session, buyer.email, data.password)


@router.post("/login", response_model=TokenOut, summary="Вход покупателя")
async def login(data: BuyerLogin, session: AsyncSession = Depends(get_session)) -> TokenOut:
    return await auth_service.login_buyer(session, data.email, data.password)


@router.post("/admin/login", response_model=TokenOut, summary="Вход администратора")
async def admin_login(data: AdminLogin, session: AsyncSession = Depends(get_session)) -> TokenOut:
    return await auth_service.login_admin(session, data.login, data.password)


@router.get("/me", response_model=BuyerOut, summary="Профиль текущего покупателя")
async def me(buyer: Buyer = Depends(get_current_buyer)) -> Buyer:
    return buyer
