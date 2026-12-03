-- =============================================================================
--  Скрипт 04: индексы (Листинги 14–20 курсовой работы по БД)
--  и индексы для таблиц веб-приложения.
-- =============================================================================

SET search_path = flights;

-- Запрос 1: поиск рейсов по дате и наличию мест, аэропорты по городу
CREATE INDEX IF NOT EXISTS idx_flight_depdate_seats
    ON flight (departure_date, available_seats) WHERE available_seats > 0;
CREATE INDEX IF NOT EXISTS idx_airport_city ON airport (city);
CREATE INDEX IF NOT EXISTS idx_ticketrate_aircompanyid ON ticket_rate (aircompany_id);

-- Запрос 2: загрузка рейсов
CREATE INDEX IF NOT EXISTS idx_flight_aircraftid ON flight (aircraft_id);
CREATE INDEX IF NOT EXISTS idx_aircraft_aircompanyid ON aircraft (aircompany_id);
CREATE INDEX IF NOT EXISTS idx_flight_booked_partial
    ON flight (aircraft_id, booked_seats) WHERE booked_seats > 0;

-- Запрос 3: поиск маршрутов с пересадками
CREATE INDEX IF NOT EXISTS idx_flight_source_seats
    ON flight (source_airport_id, available_seats) WHERE available_seats > 0;
CREATE INDEX IF NOT EXISTS idx_flight_source_departure
    ON flight (source_airport_id, departure_date, departure_time)
    WHERE available_seats > 0;

-- Запрос 4: статистика покупателей
CREATE INDEX IF NOT EXISTS idx_bookingroute_buyerid ON booking_route (buyer_id);

-- Запрос 5: доходы авиакомпаний
CREATE INDEX IF NOT EXISTS idx_ticket_date_flightid ON ticket (date, flight_id);
CREATE INDEX IF NOT EXISTS idx_ticket_flightid ON ticket (flight_id);

-- Запрос 6: загрузка маршрутной сети
CREATE INDEX IF NOT EXISTS idx_flight_airports ON flight (source_airport_id, dest_airport_id);
CREATE INDEX IF NOT EXISTS idx_ticket_ticketrateid ON ticket (ticket_rate_id);

-- Запрос 7: печатная форма билета
CREATE INDEX IF NOT EXISTS idx_ticket_bookingrouteid ON ticket (booking_route_id);
CREATE INDEX IF NOT EXISTS idx_ticket_passengerid ON ticket (passenger_id);

-- Аннулирование просроченных бронирований (фоновая задача)
CREATE INDEX IF NOT EXISTS idx_bookingroute_pending_exp
    ON booking_route (expiration_datetime) WHERE booking_status = 'pending';

-- «Когда лучше купить?»: статистика цен по маршруту и по конкретному рейсу
CREATE INDEX IF NOT EXISTS idx_priceobs_route_days
    ON price_observation (source_airport_id, dest_airport_id, days_before);
CREATE INDEX IF NOT EXISTS idx_priceobs_flight
    ON price_observation (flight_number, source_airport_id, dest_airport_id, days_before);

-- Журнал парсера
CREATE INDEX IF NOT EXISTS idx_parserlog_created ON parser_log (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_parserlog_run ON parser_log (run_id);
