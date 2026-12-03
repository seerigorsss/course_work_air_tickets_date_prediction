-- =============================================================================
--  Скрипт 03: триггеры, автоматизирующие бизнес-правила
--  (Листинги 2–4 курсовой работы по БД).
-- =============================================================================

SET search_path = flights;

-- -----------------------------------------------------------------------------
--  Обновление счётчиков мест на рейсе при продаже/аннулировании билета.
--  Контроль: количество билетов на рейс не превышает вместимость ВС.
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION trg_update_flight_seats()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        UPDATE flight
           SET booked_seats    = booked_seats + 1,
               available_seats = available_seats - 1
         WHERE flight_id = NEW.flight_id
           AND available_seats > 0;
        IF NOT FOUND THEN
            -- собственный код SQLSTATE не зависит от языка и кодировки сообщений сервера
            RAISE EXCEPTION 'Нет свободных мест на рейсе %', NEW.flight_id USING ERRCODE = 'AT001';
        END IF;
        RETURN NEW;
    ELSIF TG_OP = 'DELETE' THEN
        UPDATE flight
           SET booked_seats    = booked_seats - 1,
               available_seats = available_seats + 1
         WHERE flight_id = OLD.flight_id;
        RETURN OLD;
    END IF;
    RETURN NULL;
END;
$$;

CREATE TRIGGER trg_ticket_seats
    BEFORE INSERT OR DELETE ON ticket
    FOR EACH ROW EXECUTE FUNCTION trg_update_flight_seats();

-- -----------------------------------------------------------------------------
--  Расчёт итоговой стоимости билета: total_price = base_price * (1 + tax/100)
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION trg_calc_ticket_price()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE
    v_base NUMERIC(12,2);
    v_tax  NUMERIC(5,2);
BEGIN
    SELECT base_price, tax_percent
      INTO v_base, v_tax
      FROM ticket_rate
     WHERE ticket_rate_id = NEW.ticket_rate_id;
    NEW.total_price := ROUND(v_base * (1 + v_tax / 100.0), 2);
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_ticket_price
    BEFORE INSERT ON ticket
    FOR EACH ROW
    WHEN (NEW.total_price IS NULL OR NEW.total_price = 0)
    EXECUTE FUNCTION trg_calc_ticket_price();

-- -----------------------------------------------------------------------------
--  Перевод бронирования в статус «confirmed» при успешной оплате.
--  Срабатывает и на UPDATE: повторная попытка после неуспешной оплаты
--  обновляет ту же запись PAYMENT (ТЗ п. 4.2.6).
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION trg_confirm_booking()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.payment_status = 'success' THEN
        UPDATE booking_route
           SET booking_status = 'confirmed'
         WHERE booking_route_id = NEW.booking_route_id
           AND booking_status = 'pending';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_payment_confirm
    AFTER INSERT OR UPDATE OF payment_status ON payment
    FOR EACH ROW EXECUTE FUNCTION trg_confirm_booking();
