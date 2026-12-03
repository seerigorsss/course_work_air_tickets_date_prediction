/**
 * Панель администратора: справочники, рейсы, парсер, журнал,
 * резервные копии, отчёты. Все справочники и рейсы обслуживает
 * один обобщённый компонент CrudView, настраиваемый описанием полей.
 */
'use strict';

const panel = $('#panel');
const lookups = { airlines: [], airports: [], aircraft: [] };
let refreshTimer = null;

async function loadLookups() {
  const [airlines, airports, aircraft] = await Promise.all([
    api('/api/admin/aircompanies', { query: { limit: 1000 } }),
    api('/api/airports'),
    api('/api/admin/aircraft', { query: { limit: 1000 } }),
  ]);
  lookups.airlines = airlines.items;
  lookups.airports = airports;
  lookups.aircraft = aircraft.items;
}
const airlineName = (id) => { const a = lookups.airlines.find((x) => x.aircompany_id === id); return a ? `${a.iata_code} · ${a.name}` : id; };
const airlineOptions = () => lookups.airlines.map((a) => [a.aircompany_id, `${a.iata_code} — ${a.name}`]);
const airportOptions = () => lookups.airports.map((a) => [a.airport_id, `${a.iata_code} — ${a.city}, ${a.name}`]);
const aircraftOptions = () => lookups.aircraft.map((a) => [a.aircraft_id, `${a.tail_number} — ${a.model} (${a.total_capacity} мест, ${airlineName(a.aircompany_id)})`]);
const yesNo = (v) => (v ? '✓' : '—');
const today = (shift = 0) => { const d = new Date(); d.setDate(d.getDate() + shift); return d.toISOString().slice(0, 10); };

/* ===========================================================================
 *  Описание справочников
 * ========================================================================= */
const ENTITIES = {
  aircompanies: {
    title: 'Авиакомпании', endpoint: '/api/admin/aircompanies', id: 'aircompany_id', name: 'авиакомпанию',
    columns: [['iata_code', 'IATA', (v) => `<span class="mono">${esc(v)}</span>`], ['name', 'Название'], ['country', 'Страна'],
      ['founding_date', 'Основана', fmt.date], ['website', 'Сайт', (v) => (v ? `<a href="${esc(v)}" target="_blank" rel="noopener">${esc(v.replace(/^https?:\/\//, ''))}</a>` : '—')], ['phone', 'Телефон']],
    fields: [
      { name: 'iata_code', label: 'IATA-код', required: true, maxlength: 2, hint: '2 символа, например SU' },
      { name: 'name', label: 'Наименование', required: true },
      { name: 'country', label: 'Страна регистрации', required: true },
      { name: 'founding_date', label: 'Дата основания', type: 'date' },
      { name: 'website', label: 'Официальный сайт' },
      { name: 'phone', label: 'Телефон' },
    ],
    afterSave: loadLookups,
  },
  airports: {
    title: 'Аэропорты', endpoint: '/api/admin/airports', id: 'airport_id', name: 'аэропорт',
    columns: [['iata_code', 'IATA', (v) => `<span class="mono">${esc(v)}</span>`], ['name', 'Название'], ['city', 'Город'], ['country', 'Страна'],
      ['timezone', 'Часовой пояс'], ['terminal_count', 'Терм.'], ['runway_count', 'ВПП']],
    fields: [
      { name: 'iata_code', label: 'IATA-код', required: true, maxlength: 3, hint: '3 латинские буквы, например SVO' },
      { name: 'name', label: 'Наименование', required: true },
      { name: 'city', label: 'Город', required: true },
      { name: 'country', label: 'Страна', required: true },
      { name: 'latitude', label: 'Широта', type: 'number', step: 'any', required: true },
      { name: 'longitude', label: 'Долгота', type: 'number', step: 'any', required: true },
      { name: 'timezone', label: 'Часовой пояс (IANA)', required: true, hint: 'Например Europe/Moscow, Asia/Novosibirsk' },
      { name: 'terminal_count', label: 'Терминалов', type: 'number', required: true, value: 1 },
      { name: 'runway_count', label: 'Взлётно-посадочных полос', type: 'number', required: true, value: 1 },
    ],
    afterSave: loadLookups,
  },
  aircraft: {
    title: 'Воздушные суда', endpoint: '/api/admin/aircraft', id: 'aircraft_id', name: 'воздушное судно', airlineFilter: true,
    columns: [['tail_number', 'Борт', (v) => `<span class="mono">${esc(v)}</span>`], ['model', 'Модель'], ['manufacturer', 'Производитель'],
      ['total_capacity', 'Мест'], ['seatmap', 'Схема', (v) => `<span class="mono">${esc(v)}</span>`], ['aircompany_id', 'Авиакомпания', airlineName]],
    fields: [
      { name: 'tail_number', label: 'Бортовой номер', required: true },
      { name: 'model', label: 'Модель', required: true, hint: 'Например Airbus A320' },
      { name: 'manufacturer', label: 'Производитель', required: true },
      { name: 'total_capacity', label: 'Вместимость, мест', type: 'number', required: true },
      { name: 'seatmap', label: 'Схема рассадки', required: true, value: '3-3', hint: 'Кресел в блоках между проходами: 3-3, 2-4-2, 3-4-3' },
      { name: 'aircompany_id', label: 'Авиакомпания', type: 'select', options: airlineOptions, required: true, number: true },
    ],
    afterSave: loadLookups,
  },
  rates: {
    title: 'Тарифные планы', endpoint: '/api/admin/ticket-rates', id: 'ticket_rate_id', name: 'тариф', airlineFilter: true,
    columns: [['rate_code', 'Код', (v) => `<span class="mono">${esc(v)}</span>`], ['aircompany_id', 'Авиакомпания', airlineName], ['class_type', 'Класс', fmt.cls],
      ['base_price', 'Цена', (v, r) => fmt.money(v, r.currency)], ['tax_percent', 'Налог, %', (v) => fmt.num(v, 2)],
      ['hand_baggage_kg', 'Кладь, кг'], ['baggage_allowance_kg', 'Багаж, кг'], ['refundable', 'Возврат', yesNo], ['exchangeable', 'Обмен', yesNo]],
    fields: [
      { name: 'aircompany_id', label: 'Авиакомпания', type: 'select', options: airlineOptions, required: true, number: true },
      { name: 'rate_code', label: 'Код тарифа', required: true, maxlength: 10 },
      { name: 'class_type', label: 'Класс обслуживания', type: 'select', options: () => [['Economy', 'Эконом'], ['Business', 'Бизнес'], ['First', 'Первый']] },
      { name: 'base_price', label: 'Базовая стоимость', type: 'number', step: '0.01', required: true },
      { name: 'currency', label: 'Валюта', type: 'select', options: () => ['RUB', 'USD', 'EUR', 'GBP', 'CNY', 'TRY', 'AED', 'KZT'].map((c) => [c, c]) },
      { name: 'tax_percent', label: 'Ставка налога, %', type: 'number', step: '0.01', value: 13 },
      { name: 'hand_baggage_kg', label: 'Ручная кладь, кг', type: 'number', value: 10 },
      { name: 'baggage_allowance_kg', label: 'Багаж, кг', type: 'number', value: 23 },
      { name: 'refundable', label: 'Возвратный', type: 'checkbox' },
      { name: 'exchangeable', label: 'Обмен разрешён', type: 'checkbox' },
    ],
  },
  flights: {
    title: 'Рейсы', endpoint: '/api/admin/flights', id: 'flight_id', name: 'рейс', airlineFilter: true, dateFilter: true, pageSize: 50,
    help: 'Время вылета и прилёта указывается местное для аэропорта отправления и назначения соответственно.',
    columns: [['flight_number', 'Рейс', (v) => `<span class="mono">${esc(v)}</span>`], ['departure_date', 'Дата', fmt.date],
      ['departure_time', 'Вылет', (v) => esc(v.slice(0, 5))], ['arrival_time', 'Прилёт', (v, r) => `${esc(v.slice(0, 5))}${r.arrival_date !== r.departure_date ? ' <span class="small muted">+1</span>' : ''}`],
      ['origin', 'Откуда'], ['destination', 'Куда'], ['airline', 'Авиакомпания'], ['aircraft_model', 'ВС', (v, r) => `${esc(v)}<div class="small muted mono">${esc(r.tail_number)}</div>`],
      ['booked_seats', 'Продано', (v, r) => `${v} / ${r.capacity}`]],
    fields: [
      { name: 'flight_number', label: 'Номер рейса', required: true, hint: 'Например SU1020' },
      { name: 'aircraft_id', label: 'Воздушное судно', type: 'select', options: aircraftOptions, required: true, number: true },
      { name: 'source_airport_id', label: 'Аэропорт вылета', type: 'select', options: airportOptions, required: true, number: true },
      { name: 'dest_airport_id', label: 'Аэропорт назначения', type: 'select', options: airportOptions, required: true, number: true },
      { name: 'departure_date', label: 'Дата вылета', type: 'date', required: true },
      { name: 'departure_time', label: 'Время вылета (местное)', type: 'time', required: true },
      { name: 'arrival_date', label: 'Дата прилёта', type: 'date', required: true },
      { name: 'arrival_time', label: 'Время прилёта (местное)', type: 'time', required: true },
    ],
  },
};

/* ===========================================================================
 *  Обобщённый CRUD-компонент
 * ========================================================================= */
function fieldHtml(f, value) {
  const v = value !== undefined && value !== null ? value : (f.value !== undefined ? f.value : '');
  const req = f.required ? 'required' : '';
  let input;
  if (f.type === 'select') {
    input = `<select name="${f.name}" ${req}>${f.options().map(([k, t]) => `<option value="${esc(k)}" ${String(k) === String(v) ? 'selected' : ''}>${esc(t)}</option>`).join('')}</select>`;
  } else if (f.type === 'checkbox') {
    return `<label class="check"><input type="checkbox" name="${f.name}" ${v ? 'checked' : ''}> ${esc(f.label)}</label>`;
  } else {
    const val = f.type === 'time' && v ? String(v).slice(0, 5) : v;
    input = `<input name="${f.name}" type="${f.type || 'text'}" value="${esc(val)}" ${req} ${f.maxlength ? `maxlength="${f.maxlength}"` : ''} ${f.step ? `step="${f.step}"` : ''}>`;
  }
  return `<div class="field"><label>${esc(f.label)}</label>${input}${f.hint ? `<div class="hint">${esc(f.hint)}</div>` : ''}</div>`;
}

function readForm(form, fields) {
  const data = {};
  fields.forEach((f) => {
    const el = form.elements[f.name];
    if (f.type === 'checkbox') { data[f.name] = el.checked; return; }
    const raw = el.value.trim();
    if (raw === '') { data[f.name] = null; return; }
    data[f.name] = f.number || f.type === 'number' ? Number(raw) : raw;
  });
  return data;
}

function openEditor(cfg, item, onSaved) {
  const isNew = !item;
  const { el, close } = openModal(`
    <h2>${isNew ? 'Добавить' : 'Изменить'} ${esc(cfg.name)}</h2>
    ${cfg.help ? `<p class="small muted">${esc(cfg.help)}</p>` : ''}
    <form novalidate><div class="grid grid-2">${cfg.fields.map((f) => fieldHtml(f, item ? item[f.name] : undefined)).join('')}</div>
      <div class="modal-actions"><button type="button" class="btn btn-ghost" data-close>Отмена</button><button class="btn btn-accent" type="submit">Сохранить</button></div></form>`);
  $('[data-close]', el).addEventListener('click', close);
  $('form', el).addEventListener('submit', async (e) => {
    e.preventDefault();
    const missing = cfg.fields.filter((f) => f.required && !e.target.elements[f.name].value.trim());
    cfg.fields.forEach((f) => e.target.elements[f.name].classList && e.target.elements[f.name].classList.toggle('invalid', missing.includes(f)));
    if (missing.length) { toast(`Заполните: ${missing.map((f) => f.label).join(', ')}`, 'error'); return; }
    try {
      const body = readForm(e.target, cfg.fields);
      if (isNew) await api(cfg.endpoint, { method: 'POST', body });
      else await api(`${cfg.endpoint}/${item[cfg.id]}`, { method: 'PUT', body });
      close();
      toast('Сохранено', 'success');
      if (cfg.afterSave) await cfg.afterSave();
      onSaved();
    } catch (err) { showError(err); }
  });
}

function crudView(key) {
  const cfg = ENTITIES[key];
  const size = cfg.pageSize || 100;
  const st = { q: '', aircompany_id: '', offset: 0, date_from: today(0), date_to: today(7) };
  panel.innerHTML = `
    <section class="card">
      <div class="card-head"><h2>${esc(cfg.title)}</h2><button class="btn btn-accent" id="add">+ Добавить</button></div>
      <form class="toolbar" id="tb">
        <div class="field" style="flex:1;min-width:160px"><label>Поиск</label><input name="q" placeholder="${key === 'flights' ? 'Номер рейса' : 'Подстрока'}"></div>
        ${cfg.airlineFilter ? `<div class="field"><label>Авиакомпания</label><select name="aircompany_id"><option value="">Все</option>${airlineOptions().map(([k, t]) => `<option value="${k}">${esc(t)}</option>`).join('')}</select></div>` : ''}
        ${cfg.dateFilter ? `<div class="field"><label>С даты</label><input type="date" name="date_from" value="${st.date_from}"></div><div class="field"><label>По дату</label><input type="date" name="date_to" value="${st.date_to}"></div>` : ''}
        <button class="btn" type="submit">Найти</button>
      </form>
      <div id="tbl"></div>
    </section>`;
  const load = async () => {
    const box = $('#tbl');
    box.innerHTML = spinner();
    try {
      const query = { q: st.q, aircompany_id: st.aircompany_id, limit: size, offset: st.offset };
      if (cfg.dateFilter) Object.assign(query, { date_from: st.date_from, date_to: st.date_to });
      const page = await api(cfg.endpoint, { query });
      if (!page.items.length) { box.innerHTML = '<div class="empty">Записей не найдено</div>'; return; }
      box.innerHTML = `<div class="table-wrap"><table><thead><tr>${cfg.columns.map((c) => `<th>${esc(c[1])}</th>`).join('')}<th></th></tr></thead>
        <tbody>${page.items.map((r, i) => `<tr>${cfg.columns.map(([k, , f]) => `<td>${f ? f(r[k], r) : esc(r[k] === null ? '—' : r[k])}</td>`).join('')}
          <td class="nowrap right"><button class="btn btn-ghost btn-sm" data-edit="${i}">Изменить</button> <button class="btn btn-ghost btn-sm" data-del="${i}">Удалить</button></td></tr>`).join('')}</tbody></table></div>
        <div class="pager"><span class="muted">${st.offset + 1}–${st.offset + page.items.length} из ${page.total}</span>
          <button class="btn btn-ghost btn-sm" id="prev" ${st.offset === 0 ? 'disabled' : ''}>←</button>
          <button class="btn btn-ghost btn-sm" id="next" ${st.offset + size >= page.total ? 'disabled' : ''}>→</button></div>`;
      $$('[data-edit]', box).forEach((b) => b.addEventListener('click', () => openEditor(cfg, page.items[b.dataset.edit], load)));
      $$('[data-del]', box).forEach((b) => confirmButton(b, async () => {
        try { await api(`${cfg.endpoint}/${page.items[b.dataset.del][cfg.id]}`, { method: 'DELETE' }); toast('Запись удалена', 'success'); if (cfg.afterSave) await cfg.afterSave(); await load(); } catch (err) { showError(err); }
      }, 'Точно удалить?'));
      $('#prev', box).addEventListener('click', () => { st.offset = Math.max(0, st.offset - size); load(); });
      $('#next', box).addEventListener('click', () => { st.offset += size; load(); });
    } catch (err) { box.innerHTML = `<div class="notice notice-err">${esc(err.detail)}</div>`; }
  };
  $('#tb').addEventListener('submit', (e) => {
    e.preventDefault();
    const f = e.target.elements;
    st.q = f.q.value.trim(); st.offset = 0;
    if (f.aircompany_id) st.aircompany_id = f.aircompany_id.value;
    if (f.date_from) { st.date_from = f.date_from.value; st.date_to = f.date_to.value; }
    load();
  });
  $('#add').addEventListener('click', () => openEditor(cfg, null, load));
  load();
}

/* ===========================================================================
 *  Обзор
 * ========================================================================= */
async function overviewView() {
  const s = await api('/api/admin/summary');
  panel.innerHTML = `
    <div class="grid grid-4" style="margin-bottom:18px">
      <div class="stat"><div class="k">Покупателей</div><div class="v">${fmt.num(s.buyers)}</div></div>
      <div class="stat"><div class="k">Предстоящих рейсов</div><div class="v">${fmt.num(s.flights_upcoming)}</div></div>
      <div class="stat"><div class="k">Наблюдений цен</div><div class="v">${fmt.num(s.observations)}</div></div>
      <div class="stat"><div class="k">Парсер</div><div class="v">${s.parser_running ? badge('running') : '<span class="muted">не запущен</span>'}</div></div>
    </div>
    <section class="card"><h2>Бронирования</h2>
      <div class="grid grid-3">
        <div class="stat"><div class="k">Ожидают оплаты</div><div class="v">${fmt.num(s.bookings.pending)}</div></div>
        <div class="stat"><div class="k">Подтверждены</div><div class="v">${fmt.num(s.bookings.confirmed)}</div></div>
        <div class="stat"><div class="k">Отменены</div><div class="v">${fmt.num(s.bookings.cancelled)}</div></div>
      </div></section>
    <section class="card"><h2>Быстрые действия</h2><div class="row">
      <button class="btn btn-ghost" data-go="flights">Расписание рейсов</button>
      <button class="btn btn-ghost" data-go="parser">Запустить сбор цен</button>
      <button class="btn btn-ghost" data-go="reports">Отчёт о продажах</button>
      <button class="btn btn-ghost" data-go="backups">Резервная копия</button></div></section>`;
  $$('[data-go]').forEach((b) => b.addEventListener('click', () => show(b.dataset.go)));
}

/* ===========================================================================
 *  Парсер
 * ========================================================================= */
function runRow(r) {
  return `<tr><td class="mono">${r.run_id}</td><td>${fmt.moment(r.started_at)}</td><td>${r.finished_at ? fmt.moment(r.finished_at) : '—'}</td>
    <td>${badge(r.status === 'running' ? 'pending' : r.status === 'interrupted' ? 'info' : r.status, STATUS_TITLES[r.status])}</td>
    <td>${esc({ manual: 'вручную', schedule: 'по расписанию', resume: 'продолжение' }[r.trigger_type] || r.trigger_type)}${r.resumed_from ? ` №${r.resumed_from}` : ''}</td>
    <td class="num">${r.routes_done} / ${r.routes_total}</td><td class="num">${fmt.num(r.records_saved)}</td><td class="num">${r.errors_count}</td>
    <td><button class="btn-link small" data-logs="${r.run_id}">журнал</button></td></tr>`;
}

async function parserView() {
  const [s, runs] = await Promise.all([api('/api/admin/parser'), api('/api/admin/parser/runs')]);
  const cur = s.current_run;
  panel.innerHTML = `
    <section class="card">
      <div class="card-head"><h2>Сбор данных о ценах</h2>
        <div class="row"><button class="btn btn-success" id="start" ${s.running ? 'disabled' : ''}>▶ Запустить</button>
        <button class="btn btn-danger" id="stop">■ Остановить</button><button class="btn btn-ghost" id="refresh">Обновить</button></div></div>
      <div class="grid grid-4">
        <div class="stat"><div class="k">Состояние</div><div class="v">${s.running ? badge('pending', 'Выполняется') : '<span class="muted">Остановлен</span>'}</div></div>
        <div class="stat"><div class="k">Расписание</div><div class="v">${s.enabled ? `каждые ${s.interval_minutes} мин` : '<span class="muted">выключено</span>'}</div><div class="small muted">${s.next_run_at ? 'следующий: ' + fmt.moment(s.next_run_at) : ''}</div></div>
        <div class="stat"><div class="k">Текущий запуск</div><div class="v">${cur ? `${cur.routes_done} / ${cur.routes_total}` : '—'}</div><div class="small muted">${cur ? `сохранено ${cur.records_saved}, ошибок ${cur.errors_count}` : ''}</div></div>
        <div class="stat"><div class="k">Всего наблюдений</div><div class="v">${fmt.num(s.observations_total)}</div></div>
      </div>
      <p class="small muted" style="margin-top:12px">«Запустить» — немедленный сбор и включение расписания. «Остановить» — прерывание сбора (собранные данные сохраняются, следующий запуск продолжит с места остановки) и выключение расписания.</p>
    </section>
    <section class="card"><h2>Параметры</h2>
      <form id="pform" novalidate><div class="grid grid-3">
        <div class="field"><label>Периодичность, минут</label><input type="number" name="interval_minutes" min="1" value="${s.interval_minutes}"></div>
        <div class="field"><label>Глубина сбора, дней ${helpTip('На сколько дней вперёд запрашиваются цены')}</label><input type="number" name="depth_days" min="1" max="365" value="${s.depth_days}"></div>
        <div class="field"><label>Шаг дат вылета, дней</label><input type="number" name="step_days" min="1" max="30" value="${s.step_days}"></div>
      </div>
      <div class="field"><label>Источники</label>${s.available_sources.map((src) => `<label class="check"><input type="checkbox" name="src" value="${esc(src)}" ${s.sources.includes(src) ? 'checked' : ''}> ${esc(src === 'demo' ? 'demo — встроенный демонстрационный источник' : src === 'travelpayouts' ? 'travelpayouts — Aviasales Data API (нужен TRAVELPAYOUTS_TOKEN)' : src)}</label>`).join('')}</div>
      <div class="field"><label>Маршруты (по одному в строке, формат SVO-LED)</label><textarea name="routes" rows="6">${s.routes.map((r) => r.join('-')).join('\n')}</textarea></div>
      <label class="check"><input type="checkbox" name="enabled" ${s.enabled ? 'checked' : ''}> Запускать по расписанию</label>
      <div class="row"><span class="spacer"></span><button class="btn btn-accent" type="submit">Сохранить параметры</button></div></form>
    </section>
    <section class="card"><h2>История запусков</h2>
      ${runs.length ? `<div class="table-wrap"><table><thead><tr><th>№</th><th>Начало</th><th>Окончание</th><th>Статус</th><th>Запуск</th><th class="num">Маршруты</th><th class="num">Сохранено</th><th class="num">Ошибок</th><th></th></tr></thead>
      <tbody>${runs.map(runRow).join('')}</tbody></table></div>` : '<div class="empty">Запусков ещё не было</div>'}
    </section>`;
  $('#start').addEventListener('click', async () => { try { await api('/api/admin/parser/start', { method: 'POST' }); toast('Сбор данных запущен', 'success'); parserView(); } catch (err) { showError(err); } });
  $('#stop').addEventListener('click', async () => { try { await api('/api/admin/parser/stop', { method: 'POST' }); toast('Сбор остановлен, расписание выключено', 'success'); parserView(); } catch (err) { showError(err); } });
  $('#refresh').addEventListener('click', parserView);
  $$('[data-logs]').forEach((b) => b.addEventListener('click', () => show('logs', { run_id: b.dataset.logs })));
  $('#pform').addEventListener('submit', async (e) => {
    e.preventDefault();
    const f = e.target.elements;
    const routes = f.routes.value.split(/\n|,|;/).map((x) => x.trim().toUpperCase()).filter(Boolean).map((x) => x.split(/[-–>\s]+/).filter(Boolean));
    const body = { interval_minutes: Number(f.interval_minutes.value), depth_days: Number(f.depth_days.value), step_days: Number(f.step_days.value),
      sources: $$('input[name="src"]:checked', e.target).map((x) => x.value), routes, enabled: f.enabled.checked };
    try { await api('/api/admin/parser/settings', { method: 'PUT', body }); toast('Параметры сохранены', 'success'); parserView(); } catch (err) { showError(err); }
  });
  clearTimeout(refreshTimer);
  if (s.running) refreshTimer = setTimeout(() => { if ($('#pform')) parserView(); }, 3000);
}

/* ===========================================================================
 *  Журнал парсера
 * ========================================================================= */
function logsView(params = {}) {
  const st = { level: '', run_id: params.run_id || '', q: '', date_from: '', date_to: '', offset: 0 };
  const size = 100;
  panel.innerHTML = `<section class="card"><div class="card-head"><h2>Журнал парсера</h2></div>
    <form class="toolbar" id="lf">
      <div class="field"><label>Уровень</label><select name="level"><option value="">Все</option><option>INFO</option><option>WARNING</option><option>ERROR</option></select></div>
      <div class="field"><label>Запуск №</label><input name="run_id" type="number" style="width:110px" value="${esc(st.run_id)}"></div>
      <div class="field"><label>С</label><input type="date" name="date_from"></div><div class="field"><label>По</label><input type="date" name="date_to"></div>
      <div class="field" style="flex:1;min-width:150px"><label>Текст</label><input name="q"></div>
      <button class="btn" type="submit">Показать</button></form><div id="logs"></div></section>`;
  const load = async () => {
    const box = $('#logs'); box.innerHTML = spinner();
    try {
      const page = await api('/api/admin/parser/logs', { query: { ...st, limit: size } });
      if (!page.items.length) { box.innerHTML = '<div class="empty">Записей нет</div>'; return; }
      box.innerHTML = `<div class="table-wrap"><table><thead><tr><th>Время</th><th>Уровень</th><th>Запуск</th><th>Источник</th><th>Маршрут</th><th>HTTP</th><th>Сообщение</th></tr></thead>
        <tbody>${page.items.map((l) => `<tr><td class="nowrap small">${fmt.moment(l.created_at)}</td><td>${badge(l.level)}</td><td class="mono">${l.run_id || '—'}</td>
          <td>${esc(l.source || '—')}</td><td class="mono">${esc(l.route || '—')}</td><td class="mono">${l.http_status || '—'}</td><td>${esc(l.message)}</td></tr>`).join('')}</tbody></table></div>
        <div class="pager"><span class="muted">${st.offset + 1}–${st.offset + page.items.length} из ${page.total}</span>
          <button class="btn btn-ghost btn-sm" id="prev" ${st.offset === 0 ? 'disabled' : ''}>←</button><button class="btn btn-ghost btn-sm" id="next" ${st.offset + size >= page.total ? 'disabled' : ''}>→</button></div>`;
      $('#prev').addEventListener('click', () => { st.offset = Math.max(0, st.offset - size); load(); });
      $('#next').addEventListener('click', () => { st.offset += size; load(); });
    } catch (err) { box.innerHTML = `<div class="notice notice-err">${esc(err.detail)}</div>`; }
  };
  $('#lf').addEventListener('submit', (e) => {
    e.preventDefault();
    const f = e.target.elements;
    Object.assign(st, { level: f.level.value, run_id: f.run_id.value, q: f.q.value.trim(), date_from: f.date_from.value, date_to: f.date_to.value, offset: 0 });
    load();
  });
  load();
}

/* ===========================================================================
 *  Резервные копии
 * ========================================================================= */
async function downloadBackup(name) {
  const res = await fetch(`/api/admin/backups/${encodeURIComponent(name)}/download`, { headers: { Authorization: `Bearer ${Auth.token}` } });
  if (!res.ok) { toast('Не удалось скачать файл', 'error'); return; }
  const blob = await res.blob();
  const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = name;
  document.body.appendChild(a); a.click(); a.remove();
}

async function backupsView() {
  const list = await api('/api/admin/backups');
  panel.innerHTML = `<section class="card">
    <div class="card-head"><h2>Резервные копии базы данных</h2><button class="btn btn-accent" id="mk">Создать копию</button></div>
    <p class="small muted">Автоматическая копия создаётся сервером не реже одного раза в сутки. Восстановление заменяет все данные содержимым копии и выполняется в одной транзакции.</p>
    ${list.length ? `<div class="table-wrap"><table><thead><tr><th>Файл</th><th>Создана</th><th>Тип</th><th class="num">Размер</th><th></th></tr></thead>
    <tbody>${list.map((b, i) => `<tr><td class="mono small">${esc(b.name)}</td><td>${fmt.moment(b.created_at)}</td><td>${b.automatic ? 'автоматическая' : 'ручная'}</td><td class="num">${fmt.bytes(b.size_bytes)}</td>
      <td class="nowrap right"><button class="btn btn-ghost btn-sm" data-dl="${i}">Скачать</button> <button class="btn btn-ghost btn-sm" data-rs="${i}">Восстановить</button> <button class="btn btn-ghost btn-sm" data-rm="${i}">Удалить</button></td></tr>`).join('')}</tbody></table></div>`
    : '<div class="empty">Резервных копий пока нет</div>'}</section>`;
  $('#mk').addEventListener('click', async (e) => {
    e.currentTarget.disabled = true;
    try { const b = await api('/api/admin/backups', { method: 'POST' }); toast(`Копия ${b.name} создана`, 'success'); } catch (err) { showError(err); }
    backupsView();
  });
  $$('[data-dl]').forEach((b) => b.addEventListener('click', () => downloadBackup(list[b.dataset.dl].name)));
  $$('[data-rs]').forEach((b) => confirmButton(b, async () => {
    try { const r = await api(`/api/admin/backups/${encodeURIComponent(list[b.dataset.rs].name)}/restore`, { method: 'POST' }); toast(r.message, 'success'); await loadLookups(); } catch (err) { showError(err); }
  }, 'Данные будут заменены!'));
  $$('[data-rm]').forEach((b) => confirmButton(b, async () => {
    try { await api(`/api/admin/backups/${encodeURIComponent(list[b.dataset.rm].name)}`, { method: 'DELETE' }); backupsView(); } catch (err) { showError(err); }
  }, 'Точно удалить?'));
}

/* ===========================================================================
 *  Отчёты
 * ========================================================================= */
const REPORTS = {
  sales: { title: 'Продажи', from: -30, to: 0 },
  'flight-load': { title: 'Загрузка рейсов', from: 0, to: 7 },
  'airline-revenue': { title: 'Доходы авиакомпаний', from: -365, to: 0 },
  routes: { title: 'Популярность маршрутов', from: -30, to: 60 },
};

function reportsView() {
  panel.innerHTML = `<section class="card"><div class="card-head"><h2>Отчёты</h2></div>
    <form class="toolbar" id="rf">
      <div class="field"><label>Отчёт</label><select name="kind">${Object.entries(REPORTS).map(([k, r]) => `<option value="${k}">${r.title}</option>`).join('')}</select></div>
      <div class="field"><label>С</label><input type="date" name="date_from"></div><div class="field"><label>По</label><input type="date" name="date_to"></div>
      <div class="field" data-only="sales"><label>Группировка</label><select name="group"><option value="day">По дням</option><option value="week">По неделям</option><option value="month">По месяцам</option></select></div>
      <div class="field hidden" data-only="flight-load"><label>Авиакомпания</label><select name="aircompany_id"><option value="">Все</option>${airlineOptions().map(([k, t]) => `<option value="${k}">${esc(t)}</option>`).join('')}</select></div>
      <label class="check hidden" data-only="flight-load" style="margin-bottom:10px"><input type="checkbox" name="only_booked"> только с продажами</label>
      <button class="btn" type="submit">Сформировать</button><button class="btn btn-ghost" type="button" id="csv" disabled>CSV</button>
    </form><div id="report"></div></section>`;
  const form = $('#rf');
  let current = null;
  const setDefaults = () => {
    const r = REPORTS[form.elements.kind.value];
    form.elements.date_from.value = today(r.from); form.elements.date_to.value = today(r.to);
    $$('[data-only]', form).forEach((el) => el.classList.toggle('hidden', el.dataset.only !== form.elements.kind.value));
  };
  form.elements.kind.addEventListener('change', () => { setDefaults(); form.requestSubmit(); });
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const f = form.elements;
    const query = { date_from: f.date_from.value, date_to: f.date_to.value };
    if (f.kind.value === 'sales') query.group = f.group.value;
    if (f.kind.value === 'flight-load') { query.aircompany_id = f.aircompany_id.value; query.only_booked = f.only_booked.checked ? 'true' : ''; }
    const box = $('#report'); box.innerHTML = spinner();
    try {
      current = await api(`/api/admin/reports/${f.kind.value}`, { query });
      $('#csv').disabled = !current.rows.length;
      const money = (v) => Number(v).toLocaleString('ru-RU', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
      const cell = (v, key = '') => (v === null || v === undefined ? '—'
        : typeof v === 'number' ? (key.endsWith('_rub') ? money(v) : fmt.num(v, 2)) : esc(v));
      const totals = current.totals || {};
      const hasTotals = current.columns.some((c) => totals[c.key] !== undefined);
      box.innerHTML = `<p class="muted small">${esc(current.title)} · период ${esc(current.period)} · строк: ${current.rows.length}</p>
        ${current.rows.length ? `<div class="table-wrap"><table><thead><tr>${current.columns.map((c) => `<th>${esc(c.title)}</th>`).join('')}</tr></thead>
        <tbody>${current.rows.map((r) => `<tr>${current.columns.map((c) => `<td class="${typeof r[c.key] === 'number' ? 'num' : ''}">${c.key.includes('date') || c.key === 'period' ? fmt.date(r[c.key]) : cell(r[c.key], c.key)}</td>`).join('')}</tr>`).join('')}</tbody>
        ${hasTotals ? `<tfoot><tr>${current.columns.map((c, i) => `<td class="num">${totals[c.key] !== undefined ? cell(totals[c.key], c.key) : (i === 0 ? 'Итого' : '')}</td>`).join('')}</tr></tfoot>` : ''}</table></div>`
        : '<div class="empty">Нет данных за выбранный период</div>'}`;
    } catch (err) { box.innerHTML = `<div class="notice notice-err">${esc(err.detail)}</div>`; }
  });
  $('#csv').addEventListener('click', () => {
    if (!current) return;
    const sep = ';';
    const line = (arr) => arr.map((v) => `"${String(v === null || v === undefined ? '' : v).replace(/"/g, '""')}"`).join(sep);
    const text = [line(current.columns.map((c) => c.title)), ...current.rows.map((r) => line(current.columns.map((c) => r[c.key])))].join('\r\n');
    downloadText(`report_${form.elements.kind.value}_${form.elements.date_from.value}_${form.elements.date_to.value}.csv`, text);
  });
  setDefaults();
  form.requestSubmit();
}

/* ===========================================================================
 *  Навигация по разделам
 * ========================================================================= */
const VIEWS = {
  overview: overviewView, aircompanies: () => crudView('aircompanies'), airports: () => crudView('airports'),
  aircraft: () => crudView('aircraft'), rates: () => crudView('rates'), flights: () => crudView('flights'),
  parser: parserView, logs: logsView, backups: backupsView, reports: reportsView,
};

async function show(view, params) {
  clearTimeout(refreshTimer);
  $$('#admin-tabs button').forEach((b) => b.classList.toggle('active', b.dataset.view === view));
  history.replaceState(null, '', `/admin#${view}`);
  panel.innerHTML = spinner();
  try { await VIEWS[view](params); } catch (err) { panel.innerHTML = `<div class="card notice notice-err">${esc(err.detail || err.message)}</div>`; }
}

(async function init() {
  if (!requireRole('admin')) return;
  try {
    const me = await api('/api/admin/me');
    $('#admin-name').textContent = `${me.full_name} (${me.login})`;
    await loadLookups();
  } catch (err) {
    if (err.status === 401 || err.status === 403) { requireRole('admin'); return; }
    showError(err);
  }
  $$('#admin-tabs button').forEach((b) => b.addEventListener('click', () => show(b.dataset.view)));
  const initial = window.location.hash.slice(1);
  show(VIEWS[initial] ? initial : 'overview');
})();
