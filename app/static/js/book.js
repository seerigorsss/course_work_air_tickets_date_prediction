/**
 * Страница оформления бронирования: выбор тарифа и мест для каждого
 * сегмента, ввод паспортных данных пассажиров, создание бронирования.
 * Адрес: /book?flights=1,2&fares=10,11&pax=2
 */
'use strict';

const root = $('#book-root');
const state = { flights: [], fareIds: [], seats: [], activePax: [], pax: 1 };

function fareOf(i) { return state.flights[i].fares.find((f) => f.ticket_rate_id === state.fareIds[i]); }

function renderSegment(i) {
  const d = state.flights[i];
  const card = $(`#seg-${i}`);
  const selected = {};
  state.seats[i].forEach((seat, p) => { if (seat) selected[seat] = String(p + 1); });
  const tabs = Array.from({ length: state.pax }, (_, p) => `
    <button type="button" class="pax-tab ${state.activePax[i] === p ? 'active' : ''}" data-p="${p}">
      Пассажир ${p + 1}: <strong>${state.seats[i][p] || '—'}</strong></button>`).join('');
  $('.pax-tabs', card).innerHTML = tabs;
  $$('.pax-tab', card).forEach((b) => b.addEventListener('click', () => { state.activePax[i] = Number(b.dataset.p); renderSegment(i); }));
  renderSeatMap($('.seats', card), d.seatmap, {
    selected,
    onSelect(seat) {
      const p = state.activePax[i];
      const owner = state.seats[i].indexOf(seat);
      if (owner >= 0) state.seats[i][owner] = null; // повторный клик — снять выбор
      if (owner !== p) state.seats[i][p] = seat;
      const next = state.seats[i].findIndex((s) => !s);
      if (next >= 0) state.activePax[i] = next;
      renderSegment(i);
      renderSummary();
    },
  });
}

function renderSummary() {
  const lines = state.flights.map((d, i) => {
    const f = fareOf(i);
    return `<tr><td class="mono">${esc(d.flight_number)}</td><td>${esc(d.origin.iata_code)} → ${esc(d.destination.iata_code)}</td>
      <td>${fmt.cls(f.class_type)} <span class="small muted mono">${esc(f.rate_code)}</span></td>
      <td class="num">${fmt.money(f.total_price_rub)} × ${state.pax}</td><td class="num">${fmt.money(Number(f.total_price_rub) * state.pax)}</td></tr>`;
  }).join('');
  const total = state.flights.reduce((sum, _, i) => sum + Number(fareOf(i).total_price_rub) * state.pax, 0);
  $('#summary').innerHTML = `
    <div class="table-wrap"><table><thead><tr><th>Рейс</th><th>Маршрут</th><th>Тариф</th><th class="num">Цена</th><th class="num">Сумма</th></tr></thead>
    <tbody>${lines}</tbody><tfoot><tr><td colspan="4">Итого к оплате (с налогами)</td><td class="num">${fmt.money(total)}</td></tr></tfoot></table></div>`;
}

function collectPassengers() {
  const errors = [];
  const passengers = $$('.pax-card').map((card, p) => {
    const data = {};
    $$('input, select', card).forEach((el) => {
      data[el.name] = el.value.trim();
      const bad = el.required && !el.value.trim();
      el.classList.toggle('invalid', bad);
      if (bad) errors.push(`Пассажир ${p + 1}: заполните поле «${el.closest('.field').querySelector('label').textContent}»`);
    });
    if (!data.phone) delete data.phone;
    return data;
  });
  state.seats.forEach((list, i) => list.forEach((s, p) => {
    if (!s) errors.push(`Рейс ${state.flights[i].flight_number}: выберите место для пассажира ${p + 1}`);
  }));
  return { passengers, errors };
}

async function reloadSeatMaps() {
  for (let i = 0; i < state.flights.length; i += 1) {
    state.flights[i].seatmap = await api(`/api/flights/${state.flights[i].flight_id}/seatmap`);
    state.seats[i] = state.seats[i].map((s) => {
      const taken = state.flights[i].seatmap.rows.some((r) => r.seats.some((x) => x && x.number === s && x.occupied));
      return taken ? null : s;
    });
    renderSegment(i);
  }
}

async function submit(btn) {
  const { passengers, errors } = collectPassengers();
  if (errors.length) { toast(errors.slice(0, 3).join('. '), 'error', 7000); return; }
  btn.disabled = true;
  try {
    const booking = await api('/api/bookings', {
      method: 'POST',
      body: {
        segments: state.flights.map((d, i) => ({ flight_id: d.flight_id, ticket_rate_id: state.fareIds[i], seats: state.seats[i] })),
        passengers,
      },
    });
    window.location.href = `/bookings/${booking.booking_code}?created=1`;
  } catch (err) {
    showError(err);
    if (err.body && ['seat_taken', 'no_seats'].includes(err.body.code)) await reloadSeatMaps();
  } finally { btn.disabled = false; }
}

(async function init() {
  if (!requireRole('buyer')) return;
  const p = qs();
  const flightIds = (p.get('flights') || '').split(',').map(Number).filter(Boolean);
  const fareIds = (p.get('fares') || '').split(',').map(Number);
  state.pax = Math.min(9, Math.max(1, Number(p.get('pax')) || 1));
  if (!flightIds.length) { root.innerHTML = '<div class="card notice notice-err">Не выбран рейс. Вернитесь к <a href="/">поиску</a>.</div>'; return; }
  try {
    state.flights = await Promise.all(flightIds.map((id) => api(`/api/flights/${id}`)));
  } catch (err) { root.innerHTML = `<div class="card notice notice-err">${esc(err.detail)}</div>`; return; }

  state.flights.forEach((d, i) => {
    const wanted = d.fares.find((f) => f.ticket_rate_id === fareIds[i]);
    state.fareIds[i] = (wanted || d.fares.reduce((a, b) => (Number(a.total_price_rub) <= Number(b.total_price_rub) ? a : b))).ticket_rate_id;
    state.seats[i] = Array(state.pax).fill(null);
    state.activePax[i] = 0;
  });
  const noSeats = state.flights.find((d) => d.available_seats < state.pax);

  root.innerHTML = `
    ${noSeats ? `<div class="card notice notice-err">Мест нет: на рейсе ${esc(noSeats.flight_number)} свободно ${noSeats.available_seats}.</div>` : ''}
    ${state.flights.map((d, i) => `
      <section class="card" id="seg-${i}">
        <div class="card-head"><h2>${state.flights.length > 1 ? `Сегмент ${i + 1} из ${state.flights.length}: ` : ''}<span class="mono">${esc(d.flight_number)}</span> · ${esc(d.airline.name)}</h2>
          <span class="muted small">${esc(d.aircraft.model)}</span></div>
        ${flightSummary(d)}
        <h3 style="margin-top:18px">Тариф ${helpTip('Тариф определяет класс обслуживания, нормы багажа и условия возврата/обмена.')}</h3>
        <div class="fares-box"></div>
        <h3 style="margin-top:18px">Выбор мест ${helpTip('Выберите пассажира и нажмите на свободное место. Повторное нажатие снимает выбор.')}</h3>
        <div class="pax-tabs"></div><div class="seats"></div>
      </section>`).join('')}
    <div id="pax-forms"></div>
    <section class="card"><h2>Итого</h2><div id="summary"></div>
      <p class="small muted" style="margin-top:10px">После создания бронирования его нужно оплатить в течение срока действия, иначе оно будет аннулировано автоматически, а места освобождены.</p>
      <div class="row"><span class="spacer"></span><button class="btn btn-accent btn-lg" id="submit" ${noSeats ? 'disabled' : ''}>Забронировать</button></div>
    </section>`;

  state.flights.forEach((d, i) => {
    renderFares($('.fares-box', $(`#seg-${i}`)), d.fares, state.fareIds[i], (v) => {
      state.fareIds[i] = v;
      $$('.fare', $(`#seg-${i}`)).forEach((f) => f.classList.toggle('active', f.querySelector('input').checked));
      renderSummary();
    }, `fare-${i}`);
    renderSegment(i);
  });
  const tpl = $('#pax-template');
  for (let n = 0; n < state.pax; n += 1) {
    const node = tpl.content.cloneNode(true);
    $('.pax-no', node).textContent = n + 1;
    $('#pax-forms').appendChild(node);
  }
  $$('input[name="date_of_birth"]').forEach((el) => { el.max = new Date().toISOString().slice(0, 10); });
  renderSummary();
  $('#submit').addEventListener('click', (e) => submit(e.currentTarget));
})();
