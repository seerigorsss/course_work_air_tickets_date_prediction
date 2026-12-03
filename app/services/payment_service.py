"""
Оплата бронирований (ТЗ п. 4.1.1.1, 4.2.2, 4.2.6).

Взаимодействие с банком выполняется через интерфейс ``PaymentGateway``.
В поставке используется демонстрационный шлюз ``DemoPaymentGateway``,
имитирующий ответы банка; для подключения реального эквайринга
достаточно реализовать метод ``charge``.

Правила демо-шлюза (для проверки сценариев отказа):
  * карта, номер которой оканчивается на ``0002``, — отказ банка
    («недостаточно средств»);
  * карта, номер которой оканчивается на ``0069``, — сбой платёжного
    сервиса (недоступен);
  * остальные корректные реквизиты — успешная оплата.
"""
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import ConflictError, PaymentDeclinedError, ServiceUnavailableError
from app.models import BookingStatus, Buyer, Payment, PaymentMethod, PaymentStatus
from app.schemas.booking import PaymentOut, PaymentRequest
from app.services.booking_service import booking_amount_rub, expire_overdue_bookings, get_booking, payment_out
from app.services.common import generate_payment_number, load_currency_rates
from app.utils.timeutil import utcnow


@dataclass
class GatewayResult:
    """Ответ платёжного шлюза."""

    success: bool
    message: str
    #: True — сбой связи со шлюзом (а не отказ банка).
    unavailable: bool = False


class PaymentGateway:
    """Интерфейс платёжного шлюза."""

    async def charge(self, amount: Decimal, currency: str, request: PaymentRequest) -> GatewayResult:
        raise NotImplementedError


class DemoPaymentGateway(PaymentGateway):
    """Демонстрационный шлюз: принимает оплату без обращения к банку."""

    async def charge(self, amount: Decimal, currency: str, request: PaymentRequest) -> GatewayResult:
        if request.method == PaymentMethod.card and request.card_number:
            if request.card_number.endswith("0002"):
                return GatewayResult(False, "Банк отклонил операцию: недостаточно средств")
            if request.card_number.endswith("0069"):
                return GatewayResult(False, "Платёжный сервис временно недоступен", unavailable=True)
        return GatewayResult(True, "Оплата выполнена успешно")


#: Используемый шлюз (может быть заменён, например, в тестах).
gateway: PaymentGateway = DemoPaymentGateway()


async def pay_booking(session: AsyncSession, buyer: Buyer, code: str, request: PaymentRequest) -> PaymentOut:
    """
    Оплачивает бронирование целиком. Повторная оплата уже оплаченного
    бронирования блокируется. При отказе банка или сбое шлюза бронирование
    остаётся в статусе «ожидает оплаты», попытку можно повторить.
    """
    booking = await get_booking(session, buyer, code, lock=True)
    if booking.booking_status == BookingStatus.confirmed:
        raise ConflictError("Бронирование уже оплачено", code="already_paid")
    if booking.booking_status == BookingStatus.cancelled:
        raise ConflictError("Бронирование отменено или аннулировано — оплата невозможна", code="cancelled")
    if booking.expiration_datetime <= utcnow():
        await expire_overdue_bookings(session, buyer.buyer_id)
        raise ConflictError("Срок оплаты истёк, бронирование аннулировано", code="expired")
    if booking.payment is not None and booking.payment.payment_status == PaymentStatus.success:
        raise ConflictError("Бронирование уже оплачено", code="already_paid")

    rates = await load_currency_rates(session)
    amount = booking_amount_rub(booking, rates)
    result = await gateway.charge(amount, "RUB", request)

    status = PaymentStatus.success if result.success else PaymentStatus.failed
    payment = booking.payment
    if payment is None:
        payment = Payment(booking_route_id=booking.booking_route_id)
        session.add(payment)
        booking.payment = payment
    # повторная попытка обновляет ту же запись (одна оплата на бронирование)
    payment.payment_number = generate_payment_number()
    payment.amount = amount
    payment.currency = "RUB"
    payment.method = request.method
    payment.payment_status = status
    payment.payment_datetime = utcnow()
    await session.commit()  # триггер trg_payment_confirm подтверждает бронирование

    if not result.success:
        hint = " Бронирование сохранено в статусе «ожидает оплаты» — повторите попытку."
        if result.unavailable:
            raise ServiceUnavailableError(result.message + "." + hint, code="gateway_unavailable")
        raise PaymentDeclinedError(result.message + "." + hint)
    await session.refresh(booking, ["booking_status"])
    return payment_out(booking)
