"""API бронирований, электронных билетов и оплаты (только для покупателя)."""
import datetime as dt
from typing import List, Optional

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_session
from app.deps import get_current_buyer
from app.models import BookingStatus, Buyer
from app.schemas.booking import (
    BookingCancelOut, BookingCreate, BookingOut, BookingSummary, PaymentOut, PaymentRequest, TicketOut,
)
from app.services import booking_service, payment_service

router = APIRouter(prefix="/api", tags=["Бронирование и оплата"])


@router.post("/bookings", response_model=BookingOut, status_code=status.HTTP_201_CREATED,
             summary="Создать бронирование")
async def create_booking(data: BookingCreate, buyer: Buyer = Depends(get_current_buyer),
                         session: AsyncSession = Depends(get_session)) -> BookingOut:
    """
    Создаёт маршрут бронирования с PNR-кодом и оформляет электронные билеты
    для всех пассажиров на всех сегментах. Бронирование действительно
    до крайнего срока оплаты, после чего аннулируется автоматически.
    """
    code = await booking_service.create_booking(session, buyer, data)
    booking = await booking_service.get_booking(session, buyer, code)
    return await booking_service.booking_out(session, booking, message="Бронирование создано. Оплатите его до "
                                                                       "истечения срока действия")


@router.get("/bookings", response_model=List[BookingSummary], summary="История бронирований")
async def list_bookings(
    status_filter: Optional[BookingStatus] = Query(None, alias="status", description="pending | confirmed | cancelled"),
    date_from: Optional[dt.date] = Query(None, description="Создано не ранее, ГГГГ-ММ-ДД"),
    date_to: Optional[dt.date] = Query(None, description="Создано не позднее, ГГГГ-ММ-ДД"),
    buyer: Buyer = Depends(get_current_buyer),
    session: AsyncSession = Depends(get_session),
) -> List[BookingSummary]:
    return await booking_service.list_bookings(session, buyer, status_filter, date_from, date_to)


@router.get("/bookings/{code}", response_model=BookingOut, summary="Бронирование по PNR-коду")
async def get_booking(code: str, buyer: Buyer = Depends(get_current_buyer),
                      session: AsyncSession = Depends(get_session)) -> BookingOut:
    booking = await booking_service.get_booking(session, buyer, code)
    return await booking_service.booking_out(session, booking)


@router.post("/bookings/{code}/pay", response_model=PaymentOut, summary="Оплатить бронирование")
async def pay_booking(code: str, request: PaymentRequest, buyer: Buyer = Depends(get_current_buyer),
                      session: AsyncSession = Depends(get_session)) -> PaymentOut:
    """
    Оплачивает бронирование целиком. Повторная оплата оплаченного
    бронирования блокируется (409); при отказе банка (402) или сбое
    платёжного сервиса (503) бронирование остаётся ожидающим оплаты.
    """
    return await payment_service.pay_booking(session, buyer, code, request)


@router.post("/bookings/{code}/cancel", response_model=BookingCancelOut, summary="Отменить бронирование")
async def cancel_booking(code: str, buyer: Buyer = Depends(get_current_buyer),
                         session: AsyncSession = Depends(get_session)) -> BookingCancelOut:
    return await booking_service.cancel_booking(session, buyer, code)


@router.get("/tickets/{ticket_number}", response_model=TicketOut, summary="Электронный билет")
async def get_ticket(ticket_number: str, buyer: Buyer = Depends(get_current_buyer),
                     session: AsyncSession = Depends(get_session)) -> TicketOut:
    return await booking_service.get_ticket(session, buyer, ticket_number)
