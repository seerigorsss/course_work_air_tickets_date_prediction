/**
 * Компонент схемы салона и карточки тарифов (используется на страницах
 * рейса и оформления бронирования).
 */
'use strict';

/**
 * Отрисовывает схему салона.
 * @param {HTMLElement} container
 * @param {object} seatmap   ответ API (rows → seats, null = проход)
 * @param {object} options   selected: {seat → метка}, onSelect(seat), readonly
 */
function renderSeatMap(container, seatmap, options = {}) {
  const selected = options.selected || {};
  const rows = seatmap.rows.map((row) => {
    const cells = row.seats.map((s) => {
      if (!s) return '<span class="aisle"></span>';
      const mark = selected[s.number];
      const cls = ['seat', s.occupied ? 'occupied' : '', mark ? 'selected' : '', options.readonly ? 'readonly' : ''].join(' ');
      const title = s.occupied ? `${s.number} — занято` : `${s.number}${mark ? ' — пассажир ' + mark : ' — свободно'}`;
      return `<button type="button" class="${cls}" data-seat="${s.number}" title="${title}" ${s.occupied ? 'disabled' : ''}>${mark || s.number.replace(/^\d+/, '')}</button>`;
    }).join('');
    return `<div class="seat-row"><span class="rn">${row.row}</span>${cells}</div>`;
  }).join('');
  container.innerHTML = `
    <div class="seatmap-wrap"><div class="seatmap" aria-label="Схема салона">${rows}</div></div>
    <div class="legend"><span><i></i>Свободно</span><span><i class="o"></i>Занято</span><span><i class="s"></i>Выбрано</span>
      <span>Свободно ${seatmap.available} из ${seatmap.total} · схема ${esc(seatmap.layout)}</span></div>`;
  if (!options.readonly && options.onSelect) {
    $$('.seat:not(.occupied)', container).forEach((btn) => btn.addEventListener('click', () => options.onSelect(btn.dataset.seat)));
  }
}

/** Карточки тарифов с выбором (radio). */
function renderFares(container, fares, activeId, onChange, name) {
  container.innerHTML = `<div class="fares">${fares.map((f) => `
    <label class="fare ${f.ticket_rate_id === activeId ? 'active' : ''}">
      <input type="radio" name="${name}" value="${f.ticket_rate_id}" ${f.ticket_rate_id === activeId ? 'checked' : ''}>
      <div class="row"><strong>${fmt.cls(f.class_type)}</strong><span class="spacer"></span><span class="code">${esc(f.rate_code)}</span></div>
      <div class="fp">${fmt.money(f.total_price, f.currency)}</div>
      ${f.currency !== 'RUB' ? `<div class="small muted">≈ ${fmt.money(f.total_price_rub)}</div>` : ''}
      <ul>
        <li>Ручная кладь: ${f.hand_baggage_kg ? f.hand_baggage_kg + ' кг' : 'нет'}</li>
        <li>Багаж: ${f.baggage_allowance_kg ? f.baggage_allowance_kg + ' кг' : 'не включён'}</li>
        <li>${f.refundable ? '✓ Возврат' : '✗ Без возврата'} · ${f.exchangeable ? '✓ Обмен' : '✗ Без обмена'}</li>
        <li class="muted">База ${fmt.money(f.base_price, f.currency)} + налог ${fmt.num(f.tax_percent, 2)}%</li>
      </ul>
    </label>`).join('')}</div>`;
  if (onChange) {
    $$(`input[name="${name}"]`, container).forEach((r) => r.addEventListener('change', () => onChange(Number(r.value))));
  }
}

/** Краткое описание рейса (время, аэропорты, длительность). */
function flightSummary(d) {
  return `
    <div class="timeline">
      <div class="tl-point"><div class="t">${fmt.time(d.departure)}</div><div class="c">${esc(d.origin.city)}, ${esc(d.origin.name)} (${esc(d.origin.iata_code)})</div><div class="c">${fmt.dateLong(d.departure)}</div></div>
      <div class="tl-line">${fmt.duration(d.duration_minutes)}<div class="bar"></div>${esc(d.flight_number)}</div>
      <div class="tl-point right"><div class="t">${fmt.time(d.arrival)}</div><div class="c">${esc(d.destination.city)}, ${esc(d.destination.name)} (${esc(d.destination.iata_code)})</div><div class="c">${fmt.dateLong(d.arrival)}</div></div>
    </div>`;
}
