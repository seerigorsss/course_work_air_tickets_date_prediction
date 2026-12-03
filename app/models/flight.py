"""ORM-модель рейса и вспомогательные расчёты времени полёта."""
import datetime as dt
from typing import TYPE_CHECKING, List

from sqlalchemy import BigInteger, Date, ForeignKey, SmallInteger, String, Time
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.reference import Aircraft, Airport
from app.utils.timeutil import local_to_utc

if TYPE_CHECKING:  # pragma: no cover - только для статического анализа
    from app.models.booking import Ticket


class Flight(Base):
    """
    Конкретное выполнение рейса в конкретный день.

    Дата/время вылета и прилёта хранятся в местном времени аэропортов
    отправления и назначения соответственно; для расчёта длительности
    и стыковок они переводятся в UTC с учётом часовых поясов аэропортов.
    """

    __tablename__ = "flight"

    flight_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    flight_number: Mapped[str] = mapped_column(String(10))
    departure_date: Mapped[dt.date] = mapped_column(Date)
    departure_time: Mapped[dt.time] = mapped_column(Time)
    arrival_date: Mapped[dt.date] = mapped_column(Date)
    arrival_time: Mapped[dt.time] = mapped_column(Time)
    available_seats: Mapped[int] = mapped_column(SmallInteger)
    booked_seats: Mapped[int] = mapped_column(SmallInteger, default=0)
    source_airport_id: Mapped[int] = mapped_column(ForeignKey("airport.airport_id"))
    dest_airport_id: Mapped[int] = mapped_column(ForeignKey("airport.airport_id"))
    aircraft_id: Mapped[int] = mapped_column(ForeignKey("aircraft.aircraft_id"))

    source_airport: Mapped[Airport] = relationship(foreign_keys=[source_airport_id])
    dest_airport: Mapped[Airport] = relationship(foreign_keys=[dest_airport_id])
    aircraft: Mapped[Aircraft] = relationship()
    tickets: Mapped[List["Ticket"]] = relationship(back_populates="flight", passive_deletes="all")

    # ------------------------------------------------------------------
    #  Производные значения (требуют загруженных связей с аэропортами)
    # ------------------------------------------------------------------
    @property
    def departure_local(self) -> dt.datetime:
        """Местные дата и время вылета (без часового пояса)."""
        return dt.datetime.combine(self.departure_date, self.departure_time)

    @property
    def arrival_local(self) -> dt.datetime:
        """Местные дата и время прилёта (без часового пояса)."""
        return dt.datetime.combine(self.arrival_date, self.arrival_time)

    @property
    def departure_utc(self) -> dt.datetime:
        """Момент вылета в UTC."""
        return local_to_utc(self.departure_local, self.source_airport.timezone)

    @property
    def arrival_utc(self) -> dt.datetime:
        """Момент прилёта в UTC."""
        return local_to_utc(self.arrival_local, self.dest_airport.timezone)

    @property
    def duration_minutes(self) -> int:
        """Длительность полёта в минутах."""
        return int((self.arrival_utc - self.departure_utc).total_seconds() // 60)
