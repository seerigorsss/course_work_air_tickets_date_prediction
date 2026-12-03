/**
 * Страница поиска рейсов: форма, фильтры, сортировка, выдача результатов.
 * Параметры поиска сохраняются в адресной строке (можно делиться ссылкой).
 */
'use strict';

const form = $('#search-form');
const results = $('#results');
let selectedAirlines = new Set();

function defaultDate() {
  const d = new Date(); d.setDate(d.getDate() + 7);
  return d.toISOString().slice(0, 10);
}

/** Собирает параметры поиска из формы и панели фильтров. */
function collectParams() {
  const stops = $('input[name="max_stops"]:checked');
  return {
    origin: $('#origin').value.trim(),
    destination: $('#destination').value.trim(),
    date: $('#date').value,
    passengers: $('#passengers').value,
    sort: $('#sort').value,
    max_stops: stops ? stops.value : '1',
    class_type: $('#class_type').value,
    baggage: $('#baggage').value,
    refundable: $('#refundable').checked ? 'true' : '',
    airlines: Array.from(selectedAirlines),
  };
}

/** Восстанавливает форму из адресной строки. */
function restoreFromUrl() {
  const p = qs();
  $('#origin').value = p.get('origin') || '';
  $('#destination').value = p.get('destination') || '';
  $('#date').value = p.get('date') || defaultDate();
  $('#date').min = new Date().toISOString().slice(0, 10);
  $('#passengers').value = p.get('passengers') || '1';
  $('#sort').value = p.get('sort') || 'price';
  $('#class_type').value = p.get('class_type') || '';
  $('#baggage').value = p.get('baggage') || '';
  $('#refundable').checked = p.get('refundable') === 'true';
  const stops = p.get('max_stops') || '1';
  const radio = $(`input[name="max_stops"][value="${stops}"]`);
  if (radio) radio.checked = true;
  selectedAirlines = new Set(p.getAll('airlines'));
  return p.get('origin') && p.get('destination');
}

function validate(params) {
  const problems = [];
  ['origin', 'destination'].forEach((k) => $(`#${k}`).classList.toggle('invalid', !params[k]));
  if (!params.origin) problems.push('Укажите пункт отправления');
  if (!params.destination) problems.push('Укажите пункт назначения');
  if (!/^\d{4}-\d{2}-\d{2}$/.test(params.date)) problems.push('Укажите дату вылета в формате ГГГГ-ММ-ДД');
  if (problems.length) { toast(problems.join('. '), 'error'); return false; }
  return true;
}

function renderAirlineFilter(airlines) {
  const box = $('#airline-filter');
  if (!airlines.length) { box.innerHTML = '<span class="small muted">Нет данных</span>'; return; }
  box.innerHTML = airlines.map((a) => `
    <label class="check"><input type="checkbox" value="${esc(a.iata_code)}" ${selectedAirlines.has(a.iata_code) ? 'checked' : ''}>
      <span><span class="mono small">${esc(a.iata_code)}</span> ${esc(a.name)}</span></label>`).join('');
  $$('input', box).forEach((cb) => cb.addEventListener('change', () => {
    if (cb.checked) selectedAirlines.add(cb.value); else selectedAirlines.delete(cb.value);
    runSearch();
  }));
}

function segmentChips(it) {
  return it.segments.map((s) => `<a class="chip mono" href="/flights/${s.flight_id}" title="Подробнее о рейсе">${esc(s.flight_number)} · ${esc(s.origin.iata_code)}→${esc(s.destination.iata_code)}</a>`).join('');
}

function renderItinerary(it, pax) {
  const first = it.segments[0];
  const last = it.segments[it.segments.length - 1];
  const via = it.segments.slice(1).map((s) => s.origin.iata_code);
  const dots = via.map((_, i) => `<span class="dot" style="left:calc(${((i + 1) / (via.length + 1)) * 100}% - 5px)"></span>`).join('');
  const fare = first.fare;
  const airlineNames = Array.from(new Set(it.segments.map((s) => s.airline.name))).join(', ');
  const aircraft = Array.from(new Set(it.segments.map((s) => s.aircraft.model))).join(', ');
  const minSeats = Math.min(...it.segments.map((s) => s.available_seats));
  const flights = it.segments.map((s) => s.flight_id).join(',');
  // тариф каждого сегмента передаётся в окно анализа, чтобы цена совпадала с ценой в карточке
  const adviceFlights = it.segments.map((s) => ({ flight_id: s.flight_id, fare_id: s.fare ? s.fare.ticket_rate_id : null,
    label: `${s.flight_number} · ${s.origin.iata_code} → ${s.destination.iata_code}` }));
  const fares = it.segments.map((s) => s.fare.ticket_rate_id).join(',');
  const dayShift = it.arrival.slice(0, 10) !== it.departure.slice(0, 10) ? `<span class="small muted"> +${Math.round((new Date(it.arrival.slice(0, 10)) - new Date(it.departure.slice(0, 10))) / 864e5)} д.</span>` : '';
  return `
  <article class="card result">
    <div class="result-main">
      <div class="small muted" style="margin-bottom:6px">${esc(airlineNames)} · ${esc(aircraft)}</div>
      <div class="timeline">
        <div class="tl-point"><div class="t">${fmt.time(it.departure)}</div><div class="c">${esc(first.origin.city)}, ${esc(first.origin.iata_code)}</div><div class="c">${fmt.dateLong(it.departure)}</div></div>
        <div class="tl-line">${fmt.duration(it.duration_minutes)}<div class="bar">${dots}</div>${it.stops ? `${fmt.stops(it.stops)}: ${via.map(esc).join(', ')}` : 'Прямой рейс'}</div>
        <div class="tl-point right"><div class="t">${fmt.time(it.arrival)}${dayShift}</div><div class="c">${esc(last.destination.city)}, ${esc(last.destination.iata_code)}</div><div class="c">${fmt.dateLong(it.arrival)}</div></div>
      </div>
      <div class="chips">
        ${segmentChips(it)}
        <span class="chip">${fmt.cls(it.class_type || fare.class_type)}</span>
        <span class="chip ${it.has_baggage ? 'ok' : 'no'}">${it.has_baggage ? `Багаж ${fare.baggage_allowance_kg} кг` : 'Без багажа'}</span>
        <span class="chip ${it.refundable ? 'ok' : 'no'}">${it.refundable ? 'Возвратный' : 'Невозвратный'}</span>
        <span class="chip ${minSeats < 10 ? 'warn' : ''}">Мест: ${minSeats}</span>
      </div>
    </div>
    <div class="result-side">
      <div class="price">${fmt.money(it.price_per_passenger_rub)}</div>
      <div class="small muted">за пассажира${pax > 1 ? `<br>${fmt.money(it.total_price_rub)} за ${pax}` : ''}</div>
      <a class="btn btn-accent" href="/book?flights=${flights}&fares=${fares}&pax=${pax}">Выбрать</a>
      <button type="button" class="btn btn-ghost btn-sm advice-btn" data-advice="${esc(JSON.stringify(adviceFlights))}"
        title="Статистика цен этого рейса и совет: покупать сейчас или подождать">Когда лучше купить?</button>
    </div>
  </article>`;
}

let searchSeq = 0;
async function runSearch() {
  const params = collectParams();
  if (!validate(params)) return;
  const url = new URL(window.location.href);
  url.search = '';
  Object.entries(params).forEach(([k, v]) => { (Array.isArray(v) ? v : [v]).forEach((x) => { if (x) url.searchParams.append(k, x); }); });
  history.replaceState(null, '', url);

  const seq = ++searchSeq;
  results.innerHTML = spinner();
  $('#results-head').innerHTML = '';
  try {
    const data = await api('/api/flights/search', { query: params });
    if (seq !== searchSeq) return; // устаревший ответ
    renderAirlineFilter(data.airlines);
    $('#results-head').innerHTML = `<h2 style="margin:0">${esc(data.origin)} → ${esc(data.destination)}</h2>
      <span class="muted">${fmt.dateLong(data.date)}, пассажиров: ${data.passengers}</span><span class="spacer"></span>
      <span class="muted small">Найдено вариантов: ${data.count}</span>`;
    if (!data.items.length) {
      results.innerHTML = `<div class="card empty"><div class="big">${esc(data.message || 'Рейсы не найдены')}</div>Попробуйте изменить дату, разрешить пересадки или ослабить фильтры.</div>`;
      return;
    }
    results.innerHTML = data.items.map((it) => renderItinerary(it, data.passengers)).join('');
  } catch (err) {
    if (seq !== searchSeq) return;
    results.innerHTML = `<div class="card notice notice-err">${esc(err.detail)}</div>`;
  }
}

form.addEventListener('submit', (e) => { e.preventDefault(); selectedAirlines.clear(); runSearch(); });
// «Когда лучше купить?» — анализ цен конкретного рейса (для пересадок — по каждому сегменту)
results.addEventListener('click', (e) => {
  const btn = e.target.closest('[data-advice]');
  if (btn) openPriceAdvice(JSON.parse(btn.dataset.advice));
});
$('#swap').addEventListener('click', () => {
  const a = $('#origin').value; $('#origin').value = $('#destination').value; $('#destination').value = a;
});
$$('#filters select, #filters input[type="radio"], #refundable').forEach((node) => node.addEventListener('change', () => {
  if ($('#origin').value && $('#destination').value) runSearch();
}));

fillPlacesDatalist('places');
if (restoreFromUrl()) runSearch();
