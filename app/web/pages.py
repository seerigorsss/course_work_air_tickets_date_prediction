"""
HTML-страницы веб-интерфейса.

Страницы — шаблоны Jinja2 с общей разметкой; данные загружаются
скриптами страниц из JSON-API (ТЗ п. 4.5.4). Права доступа проверяются
на уровне API, поэтому страницы отдаются без авторизации.
"""
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app.config import BASE_DIR, get_settings

router = APIRouter(include_in_schema=False)
templates = Jinja2Templates(directory=str(BASE_DIR / "app" / "templates"))

#: Версия статических файлов (сбрасывает кеш браузера после обновления).
STATIC_VERSION = "1.3.0"


def _render(request: Request, template: str, title: str, **context) -> HTMLResponse:
    context.update({"title": title, "app_name": get_settings().app_name, "v": STATIC_VERSION})
    return templates.TemplateResponse(request, template, context)


@router.get("/", response_class=HTMLResponse)
async def index(request: Request):
    return _render(request, "index.html", "Поиск авиабилетов")


@router.get("/flights/{flight_id}", response_class=HTMLResponse)
async def flight_page(request: Request, flight_id: int):
    return _render(request, "flight.html", "Информация о рейсе", flight_id=flight_id)


@router.get("/book", response_class=HTMLResponse)
async def book_page(request: Request):
    return _render(request, "book.html", "Оформление бронирования")


@router.get("/bookings", response_class=HTMLResponse)
async def bookings_page(request: Request):
    return _render(request, "bookings.html", "Мои бронирования")


@router.get("/bookings/{code}", response_class=HTMLResponse)
async def booking_page(request: Request, code: str):
    return _render(request, "booking.html", f"Бронирование {code}", code=code.upper())


@router.get("/tickets/{number}", response_class=HTMLResponse)
async def ticket_page(request: Request, number: str):
    return _render(request, "ticket.html", f"Электронный билет {number}", number=number)


@router.get("/analytics")
async def analytics_redirect():
    """Отдельной страницы анализа цен больше нет: анализ открывается кнопкой у рейса."""
    return RedirectResponse("/", status_code=307)


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    return _render(request, "login.html", "Вход")


@router.get("/register", response_class=HTMLResponse)
async def register_page(request: Request):
    return _render(request, "register.html", "Регистрация")


@router.get("/help", response_class=HTMLResponse)
async def help_page(request: Request):
    return _render(request, "help.html", "Справка")


@router.get("/admin", response_class=HTMLResponse)
async def admin_page(request: Request):
    return _render(request, "admin.html", "Панель администратора")
