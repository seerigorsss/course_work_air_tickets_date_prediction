-- =============================================================================
--  Программная система бронирования авиабилетов
--  Скрипт 01: схема БД, перечисляемые типы и таблицы.
--
--  Основные таблицы (BUYER, PASSENGER, AIRCOMPANY, AIRPORT, AIRCRAFT,
--  TICKET_RATE, FLIGHT, BOOKING_ROUTE, TICKET, PAYMENT) перенесены из
--  курсовой работы по дисциплине «Базы данных» (Приложение А) без изменения
--  структуры. Дополнения, необходимые веб-приложению, помечены «[+]».
-- =============================================================================

CREATE SCHEMA IF NOT EXISTS flights;
SET search_path = flights;

-- ----------------------------------------------------------------------------
--  Перечисляемые типы (Листинг 1 курсовой работы по БД)
-- ----------------------------------------------------------------------------
CREATE TYPE class_type_enum     AS ENUM ('Economy', 'Business', 'First');
CREATE TYPE booking_status_enum AS ENUM ('pending', 'confirmed', 'cancelled');
CREATE TYPE payment_method_enum AS ENUM ('card', 'cash', 'sbp', 'transfer');
CREATE TYPE payment_status_enum AS ENUM ('success', 'failed', 'refunded');

-- ----------------------------------------------------------------------------
--  Независимые таблицы
-- ----------------------------------------------------------------------------

-- Покупатель — зарегистрированный пользователь системы (Листинг 21).
CREATE TABLE buyer (
    buyer_id       BIGSERIAL    PRIMARY KEY,
    email          VARCHAR(255) NOT NULL UNIQUE,
    first_name     VARCHAR(100) NOT NULL,
    last_name      VARCHAR(100) NOT NULL,
    date_of_birth  DATE         NOT NULL,
    nationality    CHAR(2)      NOT NULL,
    phone          VARCHAR(20),
    -- [+] хеш пароля для аутентификации (PBKDF2-SHA256)
    password_hash  VARCHAR(255) NOT NULL,
    -- [+] дата регистрации
    created_at     TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

-- Пассажир — физическое лицо, на которое оформляется билет (Листинг 22).
CREATE TABLE passenger (
    passenger_id    BIGSERIAL    PRIMARY KEY,
    passport_number VARCHAR(20)  NOT NULL UNIQUE,
    first_name      VARCHAR(100) NOT NULL,
    last_name       VARCHAR(100) NOT NULL,
    date_of_birth   DATE         NOT NULL,
    nationality     CHAR(2)      NOT NULL,
    phone           VARCHAR(20),
    email           VARCHAR(255)
);

-- Авиакомпания (Листинг 23).
CREATE TABLE aircompany (
    aircompany_id BIGSERIAL    PRIMARY KEY,
    iata_code     CHAR(2)      NOT NULL UNIQUE,
    name          VARCHAR(255) NOT NULL,
    country       VARCHAR(100) NOT NULL,
    founding_date DATE,
    website       VARCHAR(255),
    phone         VARCHAR(20)
);

-- Аэропорт (Листинг 24).
CREATE TABLE airport (
    airport_id     BIGSERIAL    PRIMARY KEY,
    iata_code      CHAR(3)      NOT NULL UNIQUE,
    name           VARCHAR(255) NOT NULL,
    country        VARCHAR(100) NOT NULL,
    city           VARCHAR(100) NOT NULL,
    latitude       NUMERIC(9,6) NOT NULL CHECK (latitude  BETWEEN -90  AND 90),
    longitude      NUMERIC(9,6) NOT NULL CHECK (longitude BETWEEN -180 AND 180),
    timezone       VARCHAR(50)  NOT NULL,
    terminal_count SMALLINT     NOT NULL CHECK (terminal_count > 0),
    runway_count   SMALLINT     NOT NULL CHECK (runway_count   > 0)
);

-- ----------------------------------------------------------------------------
--  Зависимые таблицы
-- ----------------------------------------------------------------------------

-- Воздушное судно (Листинг 25).
CREATE TABLE aircraft (
    aircraft_id    BIGSERIAL    PRIMARY KEY,
    tail_number    VARCHAR(20)  NOT NULL UNIQUE,
    model          VARCHAR(100) NOT NULL,
    manufacturer   VARCHAR(100) NOT NULL,
    total_capacity SMALLINT     NOT NULL CHECK (total_capacity > 0),
    seatmap        VARCHAR(20)  NOT NULL,
    aircompany_id  BIGINT       NOT NULL
        REFERENCES aircompany(aircompany_id)
        ON DELETE RESTRICT ON UPDATE CASCADE
);

-- Тарифный план авиакомпании (Листинг 26).
CREATE TABLE ticket_rate (
    ticket_rate_id       BIGSERIAL       PRIMARY KEY,
    aircompany_id        BIGINT          NOT NULL
        REFERENCES aircompany(aircompany_id)
        ON DELETE RESTRICT ON UPDATE CASCADE,
    rate_code            VARCHAR(10)     NOT NULL,
    class_type           class_type_enum NOT NULL,
    base_price           NUMERIC(12,2)   NOT NULL CHECK (base_price >= 0),
    currency             CHAR(3)         NOT NULL DEFAULT 'RUB',
    tax_percent          NUMERIC(5,2)    NOT NULL DEFAULT 0 CHECK (tax_percent >= 0),
    hand_baggage_kg      SMALLINT        NOT NULL CHECK (hand_baggage_kg >= 0),
    baggage_allowance_kg SMALLINT        NOT NULL CHECK (baggage_allowance_kg >= 0),
    refundable           BOOLEAN         NOT NULL DEFAULT FALSE,
    exchangeable         BOOLEAN         NOT NULL DEFAULT FALSE,
    UNIQUE (aircompany_id, rate_code)
);

-- Рейс — конкретное выполнение рейса в конкретный день (Листинг 27).
-- Время вылета/прилёта хранится как местное время соответствующего аэропорта.
CREATE TABLE flight (
    flight_id         BIGSERIAL   PRIMARY KEY,
    flight_number     VARCHAR(10) NOT NULL,
    departure_date    DATE        NOT NULL,
    departure_time    TIME        NOT NULL,
    arrival_date      DATE        NOT NULL,
    arrival_time      TIME        NOT NULL,
    available_seats   SMALLINT    NOT NULL CHECK (available_seats >= 0),
    booked_seats      SMALLINT    NOT NULL DEFAULT 0 CHECK (booked_seats >= 0),
    source_airport_id BIGINT      NOT NULL
        REFERENCES airport(airport_id) ON DELETE RESTRICT ON UPDATE CASCADE,
    dest_airport_id   BIGINT      NOT NULL
        REFERENCES airport(airport_id) ON DELETE RESTRICT ON UPDATE CASCADE,
    aircraft_id       BIGINT      NOT NULL
        REFERENCES aircraft(aircraft_id) ON DELETE RESTRICT ON UPDATE CASCADE,
    UNIQUE (flight_number, departure_date),
    CHECK (source_airport_id <> dest_airport_id)
);

-- Маршрут бронирования (заказ) (Листинг 28).
CREATE TABLE booking_route (
    booking_route_id    BIGSERIAL           PRIMARY KEY,
    booking_code        VARCHAR(20)         NOT NULL,
    route_code          VARCHAR(20)         NOT NULL,
    booking_status      booking_status_enum NOT NULL DEFAULT 'pending',
    booking_datetime    TIMESTAMPTZ         NOT NULL DEFAULT NOW(),
    expiration_datetime TIMESTAMPTZ         NOT NULL,
    buyer_id            BIGINT              NOT NULL
        REFERENCES buyer(buyer_id) ON DELETE RESTRICT ON UPDATE CASCADE,
    UNIQUE (booking_code, route_code),
    -- [+] PNR-код является идентификатором бронирования (раздел 2.1 РПЗ по БД)
    CONSTRAINT booking_route_booking_code_key UNIQUE (booking_code)
);

-- Электронный билет (Листинг 29).
CREATE TABLE ticket (
    ticket_id        BIGSERIAL     PRIMARY KEY,
    ticket_number    VARCHAR(30)   NOT NULL UNIQUE,
    date             DATE          NOT NULL DEFAULT CURRENT_DATE,
    seat_number      VARCHAR(5)    NOT NULL,
    total_price      NUMERIC(12,2) NOT NULL CHECK (total_price >= 0),
    passenger_id     BIGINT        NOT NULL
        REFERENCES passenger(passenger_id) ON DELETE RESTRICT ON UPDATE CASCADE,
    flight_id        BIGINT        NOT NULL
        REFERENCES flight(flight_id) ON DELETE RESTRICT ON UPDATE CASCADE,
    booking_route_id BIGINT        NOT NULL
        REFERENCES booking_route(booking_route_id) ON DELETE RESTRICT ON UPDATE CASCADE,
    ticket_rate_id   BIGINT        NOT NULL
        REFERENCES ticket_rate(ticket_rate_id) ON DELETE RESTRICT ON UPDATE CASCADE,
    -- запрет повторной продажи одного и того же места на рейсе
    UNIQUE (flight_id, seat_number)
);

-- Оплата бронирования (Листинг 30).
CREATE TABLE payment (
    payment_id       BIGSERIAL           PRIMARY KEY,
    payment_number   VARCHAR(50)         NOT NULL UNIQUE,
    amount           NUMERIC(12,2)       NOT NULL CHECK (amount > 0),
    currency         CHAR(3)             NOT NULL DEFAULT 'RUB',
    method           payment_method_enum NOT NULL,
    payment_status   payment_status_enum NOT NULL,
    payment_datetime TIMESTAMPTZ         NOT NULL DEFAULT NOW(),
    booking_route_id BIGINT              NOT NULL UNIQUE
        REFERENCES booking_route(booking_route_id)
        ON DELETE CASCADE ON UPDATE CASCADE
);

-- Последовательность для генерации номеров электронных билетов [+]
CREATE SEQUENCE ticket_number_seq START 1000001;
