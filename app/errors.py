"""
Исключения предметной области и их преобразование в HTTP-ответы.

Все ошибки возвращаются клиенту в едином JSON-формате::

    {"detail": "<сообщение для пользователя>", "code": "<машинный код>"}

что позволяет веб-интерфейсу показывать понятные сообщения
(например, «Мест нет», «Нет данных» — ТЗ п. 4.2.2).
"""
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException


class AppError(Exception):
    """Базовое исключение приложения."""

    status_code = 400
    code = "bad_request"

    def __init__(self, message: str, code: Optional[str] = None, extra: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.message = message
        if code:
            self.code = code
        self.extra = extra or {}


class NotFoundError(AppError):
    status_code = 404
    code = "not_found"


class NoDataError(NotFoundError):
    """Нет данных для анализа по маршруту (ТЗ п. 4.2.2)."""

    code = "no_data"

    def __init__(self, message: str = "Нет данных"):
        super().__init__(message)


class ConflictError(AppError):
    status_code = 409
    code = "conflict"


class NoSeatsError(ConflictError):
    """Попытка забронировать место при отсутствии свободных мест (ТЗ п. 4.2.2)."""

    code = "no_seats"

    def __init__(self, message: str = "Мест нет"):
        super().__init__(message)


class ValidationFailed(AppError):
    status_code = 422
    code = "validation_error"


class UnauthorizedError(AppError):
    status_code = 401
    code = "unauthorized"


class ForbiddenError(AppError):
    status_code = 403
    code = "forbidden"


class PaymentDeclinedError(AppError):
    status_code = 402
    code = "payment_declined"


class ServiceUnavailableError(AppError):
    status_code = 503
    code = "unavailable"


# -----------------------------------------------------------------------------
#  Перевод стандартных сообщений валидации Pydantic на русский язык
# -----------------------------------------------------------------------------
_PYDANTIC_MESSAGES = {
    "missing": "обязательное поле",
    "string_too_short": "слишком короткое значение",
    "string_too_long": "слишком длинное значение",
    "date_from_datetime_parsing": "неверный формат даты (ожидается ГГГГ-ММ-ДД)",
    "date_parsing": "неверный формат даты (ожидается ГГГГ-ММ-ДД)",
    "date_type": "неверный формат даты (ожидается ГГГГ-ММ-ДД)",
    "datetime_parsing": "неверный формат даты и времени",
    "time_parsing": "неверный формат времени (ожидается ЧЧ:ММ)",
    "int_parsing": "ожидается целое число",
    "int_type": "ожидается целое число",
    "decimal_parsing": "ожидается число",
    "float_parsing": "ожидается число",
    "greater_than": "значение слишком мало",
    "greater_than_equal": "значение слишком мало",
    "less_than": "значение слишком велико",
    "less_than_equal": "значение слишком велико",
    "enum": "недопустимое значение",
    "literal_error": "недопустимое значение",
    "bool_parsing": "ожидается логическое значение",
    "value_error": None,  # сообщение берётся из валидатора как есть
    "too_short": "список слишком короткий",
    "too_long": "список слишком длинный",
    "json_invalid": "некорректный JSON",
    "model_attributes_type": "некорректный формат данных",
}

_FIELD_TITLES = {
    "email": "e-mail", "password": "пароль", "first_name": "имя", "last_name": "фамилия",
    "date_of_birth": "дата рождения", "nationality": "гражданство", "phone": "телефон",
    "passport_number": "номер паспорта", "date": "дата вылета", "origin": "откуда",
    "destination": "куда", "passengers": "пассажиры", "seats": "места",
    "card_number": "номер карты", "card_expiry": "срок действия карты", "card_cvc": "CVC",
}


def _format_validation_errors(errors: List[Dict[str, Any]]) -> List[str]:
    """Формирует список понятных сообщений об ошибках ввода."""
    result = []
    for err in errors:
        loc = [str(p) for p in err.get("loc", []) if p not in ("body", "query", "path")]
        field = loc[-1] if loc else ""
        if field.isdigit() and len(loc) > 1:
            field = loc[-2]
        title = _FIELD_TITLES.get(field, field)
        msg = _PYDANTIC_MESSAGES.get(err.get("type", ""), err.get("msg"))
        if msg is None:
            msg = str(err.get("msg", "")).replace("Value error, ", "")
        result.append(f"{title}: {msg}" if title else msg)
    return result


def register_error_handlers(app: FastAPI) -> None:
    """Регистрирует обработчики исключений приложения."""

    @app.exception_handler(AppError)
    async def _app_error(_: Request, exc: AppError) -> JSONResponse:
        body = {"detail": exc.message, "code": exc.code}
        body.update(exc.extra)
        return JSONResponse(status_code=exc.status_code, content=body)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        messages = _format_validation_errors(exc.errors())
        return JSONResponse(
            status_code=422,
            content={
                "detail": "Некорректные данные: " + "; ".join(messages),
                "code": "validation_error",
                "errors": messages,
            },
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        detail = exc.detail
        if exc.status_code == 404 and detail == "Not Found":
            detail = "Ресурс не найден"
        return JSONResponse(status_code=exc.status_code, content={"detail": detail, "code": "http_error"})
