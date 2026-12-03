-- =============================================================================
--  Скрипт 02: таблицы, дополняющие модель курсовой работы по БД
--  и необходимые для функций веб-приложения из ТЗ:
--    * администраторы системы (разграничение прав, ТЗ п. 4.6.5);
--    * курсы валют для пересчёта стоимости в рубли;
--    * исторические наблюдения цен, собранные парсером (ТЗ п. 4.1.1.1);
--    * настройки, запуски и журнал парсера (ТЗ п. 4.1.1.2, 4.2.5).
-- =============================================================================

SET search_path = flights;

-- Администратор системы.
CREATE TABLE admin_user (
    admin_id      BIGSERIAL    PRIMARY KEY,
    login         VARCHAR(50)  NOT NULL UNIQUE,
    full_name     VARCHAR(200) NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    created_at    TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

-- Курс валюты к рублю (ISO 4217). Используется для приведения цен
-- тарифов разных авиакомпаний к единой валюте при сравнении и оплате.
CREATE TABLE currency_rate (
    currency    CHAR(3)       PRIMARY KEY,
    rate_to_rub NUMERIC(12,4) NOT NULL CHECK (rate_to_rub > 0),
    updated_at  TIMESTAMPTZ   NOT NULL DEFAULT NOW()
);

-- Наблюдение цены: «на дату observed_at билет на рейс flight_number по маршруту
-- на вылет departure_date стоил price». days_before = departure_date - observed_on.
-- Номер рейса входит в ключ: статистика и рекомендации строятся по конкретному
-- рейсу (пустая строка — источник не сообщил номер рейса).
CREATE TABLE price_observation (
    observation_id    BIGSERIAL       PRIMARY KEY,
    source            VARCHAR(30)     NOT NULL,
    source_airport_id BIGINT          NOT NULL
        REFERENCES airport(airport_id) ON DELETE CASCADE ON UPDATE CASCADE,
    dest_airport_id   BIGINT          NOT NULL
        REFERENCES airport(airport_id) ON DELETE CASCADE ON UPDATE CASCADE,
    carrier_code      VARCHAR(3)      NOT NULL DEFAULT '',
    flight_number     VARCHAR(10)     NOT NULL DEFAULT '',
    class_type        class_type_enum NOT NULL DEFAULT 'Economy',
    departure_date    DATE            NOT NULL,
    observed_at       TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
    observed_on       DATE            NOT NULL DEFAULT CURRENT_DATE,
    days_before       SMALLINT        NOT NULL CHECK (days_before >= 0),
    price             NUMERIC(12,2)   NOT NULL CHECK (price > 0),
    currency          CHAR(3)         NOT NULL DEFAULT 'RUB',
    CHECK (source_airport_id <> dest_airport_id),
    -- одно наблюдение на источник/маршрут/дату вылета/рейс/класс в сутки:
    -- повторный запуск парсера не создаёт дубликатов (ТЗ п. 4.2.5)
    CONSTRAINT price_observation_flight_key
        UNIQUE (source, source_airport_id, dest_airport_id, departure_date,
                carrier_code, flight_number, class_type, observed_on)
);

-- Настройки парсера (единственная строка с id = 1).
CREATE TABLE parser_settings (
    id               SMALLINT    PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    enabled          BOOLEAN     NOT NULL DEFAULT FALSE,
    interval_minutes INTEGER     NOT NULL DEFAULT 360 CHECK (interval_minutes >= 1),
    depth_days       INTEGER     NOT NULL DEFAULT 90  CHECK (depth_days BETWEEN 1 AND 365),
    step_days        INTEGER     NOT NULL DEFAULT 3   CHECK (step_days  BETWEEN 1 AND 30),
    sources          JSONB       NOT NULL DEFAULT '["demo"]'::jsonb,
    routes           JSONB       NOT NULL DEFAULT '[]'::jsonb,
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Запуск парсера. routes_done служит «курсором» для возобновления
-- прерванного сбора без потери уже собранных данных (ТЗ п. 4.2.5).
CREATE TABLE parser_run (
    run_id         BIGSERIAL   PRIMARY KEY,
    started_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at    TIMESTAMPTZ,
    status         VARCHAR(20) NOT NULL DEFAULT 'running'
        CHECK (status IN ('running', 'success', 'partial', 'failed', 'interrupted')),
    trigger_type   VARCHAR(20) NOT NULL DEFAULT 'manual'
        CHECK (trigger_type IN ('manual', 'schedule', 'resume')),
    routes_total   INTEGER     NOT NULL DEFAULT 0,
    routes_done    INTEGER     NOT NULL DEFAULT 0,
    records_saved  INTEGER     NOT NULL DEFAULT 0,
    errors_count   INTEGER     NOT NULL DEFAULT 0,
    resumed_from   BIGINT      REFERENCES parser_run(run_id) ON DELETE SET NULL
);

-- Журнал работы парсера.
CREATE TABLE parser_log (
    log_id      BIGSERIAL    PRIMARY KEY,
    run_id      BIGINT       REFERENCES parser_run(run_id) ON DELETE CASCADE,
    created_at  TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    level       VARCHAR(10)  NOT NULL CHECK (level IN ('INFO', 'WARNING', 'ERROR')),
    source      VARCHAR(30),
    route       VARCHAR(20),
    http_status SMALLINT,
    message     TEXT         NOT NULL
);

INSERT INTO parser_settings (id) VALUES (1);

INSERT INTO currency_rate (currency, rate_to_rub) VALUES
    ('RUB', 1.0000), ('USD', 90.0000), ('EUR', 98.0000), ('GBP', 115.0000),
    ('CNY', 12.5000), ('TRY', 2.7000), ('AED', 24.5000), ('KZT', 0.1800);
