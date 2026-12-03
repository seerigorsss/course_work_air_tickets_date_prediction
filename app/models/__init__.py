"""ORM-модели предметной области (схема БД ``flights``)."""
from app.models.booking import BookingRoute, Buyer, Passenger, Payment, Ticket
from app.models.enums import BookingStatus, ClassType, PaymentMethod, PaymentStatus
from app.models.flight import Flight
from app.models.reference import AirCompany, Aircraft, Airport, CurrencyRate, TicketRate
from app.models.system import AdminUser, ParserLog, ParserRun, ParserSettings, PriceObservation

__all__ = [
    "AdminUser", "AirCompany", "Aircraft", "Airport", "BookingRoute", "BookingStatus",
    "Buyer", "ClassType", "CurrencyRate", "Flight", "ParserLog", "ParserRun",
    "ParserSettings", "Passenger", "Payment", "PaymentMethod", "PaymentStatus",
    "PriceObservation", "Ticket", "TicketRate",
]
