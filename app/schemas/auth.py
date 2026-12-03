"""Схемы регистрации и аутентификации."""
import datetime as dt
from typing import Optional

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.config import get_settings
from app.schemas import validators as v


class BuyerRegister(BaseModel):
    """Данные для регистрации покупателя (ТЗ п. 4.1.1.1)."""

    email: EmailStr = Field(description="Адрес электронной почты — уникальный логин")
    password: str = Field(min_length=6, max_length=128, description="Пароль (не менее 6 символов)")
    first_name: str = Field(min_length=1, max_length=100)
    last_name: str = Field(min_length=1, max_length=100)
    date_of_birth: dt.date
    nationality: str = Field(default="RU", description="Код страны ISO 3166-1 alpha-2")
    phone: Optional[str] = None

    _names = field_validator("first_name", "last_name")(classmethod(lambda cls, x: v.person_name(x)))
    _nat = field_validator("nationality")(classmethod(lambda cls, x: v.nationality(x)))
    _phone = field_validator("phone")(classmethod(lambda cls, x: v.phone(x)))

    @field_validator("email")
    @classmethod
    def _email_lower(cls, value: str) -> str:
        return value.lower()

    @field_validator("date_of_birth")
    @classmethod
    def _dob(cls, value: dt.date) -> dt.date:
        return v.birth_date(value, min_age=get_settings().min_buyer_age)


class BuyerLogin(BaseModel):
    """Вход покупателя."""

    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class AdminLogin(BaseModel):
    """Вход администратора."""

    login: str = Field(min_length=1, max_length=50)
    password: str = Field(min_length=1, max_length=128)


class BuyerOut(BaseModel):
    """Профиль покупателя."""

    model_config = ConfigDict(from_attributes=True)

    buyer_id: int
    email: str
    first_name: str
    last_name: str
    date_of_birth: dt.date
    nationality: str
    phone: Optional[str] = None


class TokenOut(BaseModel):
    """Ответ на успешный вход: токен доступа и роль."""

    access_token: str
    token_type: str = "bearer"
    role: str
    display_name: str
