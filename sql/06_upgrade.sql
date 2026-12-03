-- =============================================================================
--  Скрипт 06: обновление ранее созданной БД до текущей версии схемы.
--  Идемпотентен: повторный запуск ничего не меняет. Выполняется командой
--      python -m app.cli upgrade
--  (а также автоматически при запуске сервера и при setup).
--
--  Версия 2: анализ цен по конкретному рейсу — номер рейса становится
--  обязательным полем наблюдения цены и входит в ключ уникальности.
-- =============================================================================
SET search_path = flights;

UPDATE price_observation SET flight_number = '' WHERE flight_number IS NULL;
ALTER TABLE price_observation ALTER COLUMN flight_number SET DEFAULT '';
ALTER TABLE price_observation ALTER COLUMN flight_number SET NOT NULL;

DO $$
DECLARE
    c TEXT;
BEGIN
    -- старый ключ уникальности (без номера рейса) имел автоматически созданное имя
    FOR c IN
        SELECT conname FROM pg_constraint
         WHERE conrelid = 'flights.price_observation'::regclass
           AND contype = 'u' AND conname <> 'price_observation_flight_key'
    LOOP
        EXECUTE format('ALTER TABLE flights.price_observation DROP CONSTRAINT %I', c);
    END LOOP;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                    WHERE conrelid = 'flights.price_observation'::regclass
                      AND conname = 'price_observation_flight_key') THEN
        ALTER TABLE flights.price_observation
            ADD CONSTRAINT price_observation_flight_key
            UNIQUE (source, source_airport_id, dest_airport_id, departure_date,
                    carrier_code, flight_number, class_type, observed_on);
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_priceobs_flight
    ON price_observation (flight_number, source_airport_id, dest_airport_id, days_before);
