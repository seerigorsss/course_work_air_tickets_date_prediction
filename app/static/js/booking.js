/**
 * Страница бронирования: статус, срок оплаты, электронные билеты,
 * оплата (карта / СБП / перевод) и отмена.
 */
'use strict';

const box = $('#booking');
const code = box.dataset.code;
let timer = null;
let method = 'card';

function countdown(seconds) {
  clearInterval(timer);
  const el = $('#countdown');
  if (!el) return;
  let left = seconds;
  const tick = () => {
    if (left <= 0) { clearInterval(timer); el.textContent = '00:00'; setTimeout(load, 1500); return; }
    const m = Math.floor(left / 60); const s = left % 60;
    el.textContent = `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
    left -= 1;
  };
  tick();
  timer = setInterval(tick, 1000);
}

function ticketsTable(b) {
  if (!b.tickets.length) return '<p class="muted">Билеты аннулированы.</p>';
  return `<div class="table-wrap"><table>
    <thead><tr><th>Билет</th><th>Пассажир</th><th>Рейс</th><th>Вылет</th><th>Место</th><th>Тариф</th><th class="num">Стоимость</th></tr></thead>
    <tbody>${b.tickets.map((t) => `<tr>
      <td><a class="mono" href="/tickets/${esc(t.ticket_number)}">${esc(t.ticket_number)}</a></td>
      <td>${esc(t.passenger_name)}<div class="small muted mono">${esc(t.passport_number)}</div></td>
      <td><span class="mono">${esc(t.flight_number)}</span><div class="small muted">${esc(t.origin)} → ${esc(t.destination)}</div></td>
      <td class="nowrap">${fmt.date(t.departure)} ${fmt.time(t.departure)}</td>
      <td class="mono">${esc(t.seat_number)}</td>
      <td>${fmt.cls(t.class_type)}<div class="small muted">${t.baggage_allowance_kg ? 'багаж ' + t.baggage_allowance_kg + ' кг' : 'без багажа'}, ${t.refundable ? 'возвратный' : 'невозвратный'}</div></td>
      <td class="num">${fmt.money(t.total_price, t.currency)}</td></tr>`).join('')}</tbody></table></div>`;
}

function paymentForm(b) {
  return `<section class="card" id="pay-card">
    <h2>Оплата бронирования</h2>
    <div class="method-tabs">
      <button type="button" class="method-tab" data-m="card">Банковская карта</button>
      <button type="button" class="method-tab" data-m="sbp">СБП</button>
      <button type="button" class="method-tab" data-m="transfer">Банковский перевод</button>
    </div>
    <form id="pay-form" novalidate>
      <div data-for="card" class="grid grid-2">
        <div class="field"><label>Номер карты ${helpTip('Демонстрационный платёжный шлюз: 4111 1111 1111 1111 — успешно, карта на …0002 — отказ банка, на …0069 — сбой платёжного сервиса.')}</label>
          <input name="card_number" inputmode="numeric" autocomplete="cc-number" placeholder="0000 0000 0000 0000" maxlength="23"></div>
        <div class="field"><label>Владелец карты</label><input name="card_holder" autocomplete="cc-name" placeholder="IVAN IVANOV"></div>
        <div class="field"><label>Срок действия</label><input name="card_expiry" autocomplete="cc-exp" placeholder="ММ/ГГ" maxlength="5"></div>
        <div class="field"><label>CVC</label><input name="card_cvc" autocomplete="cc-csc" inputmode="numeric" maxlength="4" type="password"></div>
      </div>
      <div data-for="sbp" class="field hidden"><label>Телефон, привязанный к банку</label><input name="phone" placeholder="+7 900 123-45-67"></div>
      <div data-for="transfer" class="field hidden"><label>Номер счёта отправителя (20 цифр)</label><input name="account_number" inputmode="numeric" maxlength="24"></div>
      <p class="small muted">Реквизиты передаются платёжному шлюзу и не сохраняются в системе.</p>
      <div class="row"><span class="spacer"></span><button class="btn btn-success btn-lg" type="submit">Оплатить ${fmt.money(b.total_amount_rub)}</button></div>
    </form>
  </section>`;
}

function bindPayment() {
  const card = $('#pay-card');
  if (!card) return;
  const setMethod = (m) => {
    method = m;
    $$('.method-tab', card).forEach((t) => t.classList.toggle('active', t.dataset.m === m));
    $$('[data-for]', card).forEach((el) => el.classList.toggle('hidden', el.dataset.for !== m));
  };
  $$('.method-tab', card).forEach((t) => t.addEventListener('click', () => setMethod(t.dataset.m)));
  setMethod(method);
  const num = $('input[name="card_number"]', card);
  num.addEventListener('input', () => { num.value = num.value.replace(/\D/g, '').slice(0, 19).replace(/(\d{4})(?=\d)/g, '$1 '); });
  const exp = $('input[name="card_expiry"]', card);
  exp.addEventListener('input', () => { const v = exp.value.replace(/\D/g, '').slice(0, 4); exp.value = v.length > 2 ? `${v.slice(0, 2)}/${v.slice(2)}` : v; });

  $('#pay-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const fields = Object.fromEntries(new FormData(e.target).entries());
    const body = { method };
    if (method === 'card') Object.assign(body, { card_number: fields.card_number, card_holder: fields.card_holder, card_expiry: fields.card_expiry, card_cvc: fields.card_cvc });
    if (method === 'sbp') body.phone = fields.phone;
    if (method === 'transfer') body.account_number = fields.account_number;
    const btn = $('button[type="submit"]', e.target);
    btn.disabled = true;
    try {
      await api(`/api/bookings/${code}/pay`, { method: 'POST', body });
      toast('Оплата прошла успешно. Бронирование подтверждено', 'success');
      await load();
    } catch (err) {
      showError(err);
      // при отказе банка/сбое шлюза форма сохраняет введённые данные; 409 — состояние изменилось
      if (err.status === 409) await load(false);
    } finally { btn.disabled = false; }
  });
}

async function load(showSpinner = true) {
  if (showSpinner && !box.dataset.loaded) box.innerHTML = spinner();
  let b;
  try { b = await api(`/api/bookings/${code}`); } catch (err) {
    box.innerHTML = `<div class="card notice notice-err">${esc(err.detail)}</div>`; return;
  }
  box.dataset.loaded = '1';
  const created = qs().get('created') === '1' && b.status === 'pending';
  const p = b.payment;
  box.innerHTML = `
    <div class="page-head"><div><div class="muted small">Бронирование (PNR-код)</div><span class="pnr">${esc(b.booking_code)}</span></div>
      <a class="btn btn-ghost" href="/bookings">Все бронирования</a></div>
    ${created ? '<div class="notice notice-ok" style="margin-bottom:16px">Бронирование создано, электронные билеты оформлены. Оплатите заказ до истечения срока действия.</div>' : ''}
    ${b.message && !created ? `<div class="notice notice-info" style="margin-bottom:16px">${esc(b.message)}</div>` : ''}
    <section class="card">
      <div class="kv" style="margin-top:0">
        <div><div class="k">Статус</div><div class="v">${badge(b.status, b.status_title)}</div></div>
        <div><div class="k">Маршрут</div><div class="v mono">${esc(b.route)}</div><div class="small muted">код маршрута ${esc(b.route_code)}</div></div>
        <div><div class="k">Сумма</div><div class="v">${fmt.money(b.total_amount_rub)}</div></div>
        <div><div class="k">Создано</div><div class="v">${fmt.moment(b.booking_datetime)}</div></div>
        <div><div class="k">Оплатить до</div><div class="v">${b.status === 'pending' ? `${fmt.moment(b.expiration_datetime)}<div class="small">осталось <span class="countdown" id="countdown"></span></div>` : '—'}</div></div>
        <div><div class="k">Оплата</div><div class="v">${p ? `${badge(p.payment_status)} <span class="small muted">${esc(METHOD_TITLES[p.method] || p.method)}</span><div class="small muted mono">${esc(p.payment_number)}</div>` : 'нет'}</div></div>
      </div>
    </section>
    <section class="card"><h2>Электронные билеты</h2>${ticketsTable(b)}</section>
    ${b.can_pay ? paymentForm(b) : ''}
    ${b.can_cancel ? `<div class="row no-print"><span class="spacer"></span><button class="btn btn-ghost" id="cancel">${b.status === 'confirmed' ? 'Отменить и вернуть средства' : 'Отменить бронирование'}</button></div>` : ''}`;
  bindPayment();
  if (b.status === 'pending' && b.seconds_to_expire !== null) countdown(b.seconds_to_expire);
  const cancelBtn = $('#cancel');
  if (cancelBtn) {
    confirmButton(cancelBtn, async () => {
      try {
        const r = await api(`/api/bookings/${code}/cancel`, { method: 'POST' });
        toast(r.message, 'success');
        await load(false);
      } catch (err) { showError(err); }
    }, 'Подтвердите отмену (нажмите ещё раз)');
  }
}

if (requireRole('buyer')) load();
