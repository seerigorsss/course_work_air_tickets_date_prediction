-- =============================================================================
--  Скрипт 05: просмотр данных (только чтение, ничего не изменяет).
--  Запуск:  psql -h 127.0.0.1 -U postgres -d airtickets -f sql/05_inspect.sql
--  или откройте файл в pgAdmin: Query Tool → Open File → Execute (F5).
-- =============================================================================
SET search_path = flights;

-- 1. Количество записей во всех таблицах
SELECT 'aircompany'        AS таблица, COUNT(*) AS записей FROM aircompany
UNION ALL SELECT 'airport',           COUNT(*) FROM airport
UNION ALL SELECT 'aircraft',          COUNT(*) FROM aircraft
UNION ALL SELECT 'ticket_rate',       COUNT(*) FROM ticket_rate
UNION ALL SELECT 'flight',            COUNT(*) FROM flight
UNION ALL SELECT 'buyer',             COUNT(*) FROM buyer
UNION ALL SELECT 'passenger',         COUNT(*) FROM passenger
UNION ALL SELECT 'booking_route',     COUNT(*) FROM booking_route
UNION ALL SELECT 'ticket',            COUNT(*) FROM ticket
UNION ALL SELECT 'payment',           COUNT(*) FROM payment
UNION ALL SELECT 'price_observation', COUNT(*) FROM price_observation
UNION ALL SELECT 'parser_run',        COUNT(*) FROM parser_run
UNION ALL SELECT 'parser_log',        COUNT(*) FROM parser_log
UNION ALL SELECT 'admin_user',        COUNT(*) FROM admin_user;

-- 2. Рейсы на завтра: маршрут, авиакомпания, ВС, загрузка
SELECT f.flight_number AS рейс, s.iata_code || ' → ' || d.iata_code AS маршрут,
       f.departure_time AS вылет, f.arrival_time AS прилёт, a.name AS авиакомпания,
       ac.model AS вс, f.booked_seats AS продано, f.available_seats AS свободно
  FROM flight f
  JOIN airport s     ON s.airport_id = f.source_airport_id
  JOIN airport d     ON d.airport_id = f.dest_airport_id
  JOIN aircraft ac   ON ac.aircraft_id = f.aircraft_id
  JOIN aircompany a  ON a.aircompany_id = ac.aircompany_id
 WHERE f.departure_date = CURRENT_DATE + 1
 ORDER BY f.departure_time
 LIMIT 20;

-- 3. Последние бронирования с билетами и оплатой
SELECT br.booking_code AS pnr, br.booking_status AS статус, b.email AS покупатель,
       COUNT(t.ticket_id) AS билетов, p.amount AS сумма_руб, p.payment_status AS оплата,
       br.booking_datetime AS создано
  FROM booking_route br
  JOIN buyer b        ON b.buyer_id = br.buyer_id
  LEFT JOIN ticket t  ON t.booking_route_id = br.booking_route_id
  LEFT JOIN payment p ON p.booking_route_id = br.booking_route_id
 GROUP BY br.booking_route_id, b.email, p.amount, p.payment_status
 ORDER BY br.booking_datetime DESC
 LIMIT 15;

-- 4. Проверка бизнес-правил: счётчики мест совпадают с билетами, места не продаются сверх вместимости
SELECT COUNT(*) FILTER (WHERE f.booked_seats <> (SELECT COUNT(*) FROM ticket t WHERE t.flight_id = f.flight_id))
           AS рейсов_с_неверным_счётчиком,
       COUNT(*) FILTER (WHERE f.booked_seats + f.available_seats <> ac.total_capacity)
           AS рейсов_с_нарушением_вместимости
  FROM flight f JOIN aircraft ac ON ac.aircraft_id = f.aircraft_id;

-- 5. Исторические наблюдения цен по рейсам (данные для окна «Когда лучше купить?»)
SELECT po.flight_number AS рейс, s.iata_code || ' → ' || d.iata_code AS маршрут, po.source AS источник,
       COUNT(*) AS наблюдений, COUNT(DISTINCT po.departure_date) AS дат_вылета,
       MIN(po.observed_on) AS с, MAX(po.observed_on) AS по,
       ROUND(AVG(po.price)) AS средняя_цена, MIN(po.price) AS мин, MAX(po.price) AS макс
  FROM price_observation po
  JOIN airport s ON s.airport_id = po.source_airport_id
  JOIN airport d ON d.airport_id = po.dest_airport_id
 GROUP BY 1, 2, 3
 ORDER BY 2, 1;

-- 6. Средняя цена рейса SU1020 по дням до вылета (то, что рисует график; шаг 3 дня)
SELECT (po.days_before / 3) * 3 AS дней_до_вылета, ROUND(AVG(po.price)) AS средняя_цена,
       MIN(po.price) AS мин, MAX(po.price) AS макс, COUNT(*) AS наблюдений
  FROM price_observation po
 WHERE po.flight_number = 'SU1020' AND po.class_type = 'Economy'
 GROUP BY 1
 ORDER BY 1 DESC;
