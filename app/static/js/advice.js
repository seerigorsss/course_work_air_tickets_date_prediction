/**
 * Окно «Когда лучше купить?» для конкретного рейса:
 *   — вердикт: покупать сейчас или подождать (сколько и до какой даты);
 *   — шкала «зелёный → красный»: цена оптимальна / может ещё снизиться / будет только расти;
 *   — вероятность снижения (роста) цены и интервал прогноза через неделю;
 *   — из чего складывается прогноз: поправки на дату вылета и уровень цены этого вылета;
 *   — график: обычная цена, прогноз для этого вылета с интервалом, цены этого вылета,
 *     лучший период покупки, отметка текущего момента; сохранение графика в PNG.
 * Данные и рекомендация приходят из GET /api/flights/{id}/price-advice.
 */
'use strict';

const ADVICE_ZONES = {
  best: { fill: 'rgba(29, 138, 91, 0.16)', swatch: 'rgba(29, 138, 91, 0.55)', label: 'Лучший период покупки' },
  bad: { fill: 'rgba(194, 59, 59, 0.09)', swatch: 'rgba(194, 59, 59, 0.45)', label: 'Дорогой период' },
};
const ADVICE_ICONS = { optimal: '✓', may_drop: '⏳', rising: '↗', unknown: '?' };
const GAUGE_LABELS = [['optimal', 'Цена оптимальна'], ['may_drop', 'Может ещё снизиться'], ['rising', 'Будет только расти']];

let adviceChart = null;
let chartJsPromise = null;

/** Chart.js подгружается только при первом открытии окна. */
function loadChartJs() {
  if (window.Chart) return Promise.resolve();
  if (!chartJsPromise) {
    chartJsPromise = new Promise((resolve, reject) => {
      const s = document.createElement('script');
      s.src = '/static/vendor/chart.umd.min.js';
      s.onload = resolve;
      s.onerror = () => { chartJsPromise = null; reject(new Error('Не удалось загрузить библиотеку графиков')); };
      document.head.appendChild(s);
    });
  }
  return chartJsPromise;
}

/** Плагин: цветные зоны по оси «дни до вылета». */
const adviceZonesPlugin = {
  id: 'adviceZones',
  beforeDatasetsDraw(c, args, opts) {
    const { ctx, chartArea, scales } = c;
    ctx.save();
    (opts.zones || []).forEach((z) => {
      // зона охватывает дни целиком: от начала дня days_from до конца дня days_to
      const a = scales.x.getPixelForValue(z.days_from + 0.5);
      const b = scales.x.getPixelForValue(Math.max(z.days_to - 0.5, 0));
      const left = Math.max(Math.min(a, b), chartArea.left);
      const right = Math.min(Math.max(a, b), chartArea.right);
      if (right <= left) return;
      ctx.fillStyle = (ADVICE_ZONES[z.kind] || ADVICE_ZONES.best).fill;
      ctx.fillRect(left, chartArea.top, right - left, chartArea.bottom - chartArea.top);
    });
    ctx.restore();
  },
};

/** Плагин: вертикальная отметка «сегодня» (сколько дней осталось до вылета). */
const adviceTodayPlugin = {
  id: 'adviceToday',
  afterDatasetsDraw(c, args, opts) {
    if (opts.daysLeft === null || opts.daysLeft === undefined || opts.daysLeft < 0) return;
    const { ctx, chartArea, scales } = c;
    const x = scales.x.getPixelForValue(opts.daysLeft);
    if (x < chartArea.left - 1 || x > chartArea.right + 1) return;
    ctx.save();
    ctx.strokeStyle = '#0f1f3d'; ctx.lineWidth = 1.5; ctx.setLineDash([5, 4]);
    ctx.beginPath(); ctx.moveTo(x, chartArea.top); ctx.lineTo(x, chartArea.bottom); ctx.stroke();
    ctx.setLineDash([]);
    ctx.font = '600 11px sans-serif';
    const text = 'сегодня';
    const w = ctx.measureText(text).width + 10;
    const bx = Math.min(Math.max(x - w / 2, chartArea.left), chartArea.right - w);
    ctx.fillStyle = '#0f1f3d'; ctx.fillRect(bx, chartArea.top, w, 17);
    ctx.fillStyle = '#ffffff'; ctx.textBaseline = 'middle'; ctx.fillText(text, bx + 5, chartArea.top + 9);
    ctx.restore();
  },
};

/** Плагин: белый фон (иначе сохранённый PNG будет прозрачным). */
const adviceWhiteBg = {
  id: 'adviceWhiteBg',
  beforeDraw(c) {
    const { ctx, width, height } = c;
    ctx.save(); ctx.globalCompositeOperation = 'destination-over';
    ctx.fillStyle = '#ffffff'; ctx.fillRect(0, 0, width, height); ctx.restore();
  },
};

/** Значок зоны для легенды графика — закрашенный прямоугольник. */
function zoneSwatch(color) {
  const c = document.createElement('canvas');
  c.width = 14; c.height = 11;
  const g = c.getContext('2d');
  g.fillStyle = color; g.fillRect(0, 0, c.width, c.height);
  return c;
}

const HIDDEN_SERIES = ['_low'];

function drawAdviceChart(canvas, a) {
  const pts = a.points;
  const fc = a.forecast;
  const xy = (list, key) => list.map((p) => ({ x: p.days_before, y: Number(p[key]) }));
  const daysLeft = a.flight.days_left;
  const future = pts.filter((p) => p.forecast_low !== null && p.forecast_low !== undefined);
  const datasets = [];
  if (future.length) {
    datasets.push({ label: 'Интервал прогноза (80 %)', data: xy(future, 'forecast_high'), borderWidth: 0, pointRadius: 0, fill: '+1', backgroundColor: 'rgba(31, 95, 191, 0.14)', tension: 0.35 });
    datasets.push({ label: '_low', data: xy(future, 'forecast_low'), borderWidth: 0, pointRadius: 0, fill: false, tension: 0.35 });
  }
  datasets.push({ label: 'Обычная цена для этой даты вылета', data: xy(pts, 'smoothed_price'), borderColor: '#8a94a6', backgroundColor: '#8a94a6', borderDash: [6, 4], borderWidth: 1.8, pointRadius: 0, pointHitRadius: 8, tension: 0.35 });
  if (future.length && fc && fc.forecast_now !== null) {
    const line = xy(future, 'forecast_price').concat([{ x: daysLeft, y: Number(fc.forecast_now) }]);
    datasets.push({ label: 'Прогноз для этого вылета', data: line, borderColor: '#1f5fbf', backgroundColor: '#1f5fbf', borderWidth: 2.6, pointRadius: 0, pointHitRadius: 8, tension: 0.35 });
  }
  if (fc && fc.observations.length) {
    datasets.push({ label: 'Цены этого вылета', type: 'scatter', data: fc.observations.map((o) => ({ x: o.days_before, y: Number(o.price) })),
      backgroundColor: 'rgba(15, 31, 61, 0.55)', borderColor: 'rgba(15, 31, 61, 0.55)', pointRadius: 2.6, pointHoverRadius: 4 });
  }
  if (daysLeft >= 0) {
    const curLabel = { booking: 'Цена сейчас (тариф)', observed: 'Цена сейчас', estimated: 'Оценка цены сейчас' }[a.current_price.kind];
    datasets.push({ label: curLabel || 'Цена сейчас', type: 'scatter',
      data: [{ x: daysLeft, y: Number(a.current_price.price) }], backgroundColor: '#e8a33d', borderColor: '#0f1f3d', borderWidth: 2, pointRadius: 7, pointHoverRadius: 8 });
  }
  const zoneKinds = Array.from(new Set((a.recommendation.zones || []).map((z) => z.kind))).filter((k) => ADVICE_ZONES[k]);
  const f = a.flight;
  const scopeNote = a.scope === 'flight' ? '' : ` · ${a.scope_title.charAt(0).toLowerCase()}${a.scope_title.slice(1)}`;
  const pngTitle = `${f.flight_number} · ${f.origin_city} (${f.origin}) → ${f.destination_city} (${f.destination}) · вылет ${fmt.date(f.departure)}${scopeNote}`;
  if (adviceChart) adviceChart.destroy();
  adviceChart = new Chart(canvas, {
    type: 'line',
    data: { datasets },
    options: {
      responsive: true, maintainAspectRatio: false, animation: { duration: 250 },
      interaction: { mode: 'nearest', axis: 'x', intersect: false },
      scales: {
        x: { type: 'linear', reverse: true, min: 0, title: { display: true, text: 'Дней до вылета' }, ticks: { stepSize: 10 } },
        y: { title: { display: true, text: 'Цена билета, ₽' }, ticks: { callback: (v) => fmt.num(v) } },
      },
      plugins: {
        // заголовок включается только на время сохранения в PNG (в окне рейс указан над графиком)
        title: { display: false, text: pngTitle, color: '#0f1f3d', font: { size: 13, weight: '600' }, padding: { bottom: 6 } },
        legend: {
          onClick(e, item, legend) {
            if (item.datasetIndex === undefined) return; // зоны — не наборы данных, скрывать нечего
            Chart.defaults.plugins.legend.onClick.call(this, e, item, legend);
          },
          labels: {
            usePointStyle: true, boxHeight: 7,
            generateLabels(chart) {
              const items = Chart.defaults.plugins.legend.labels.generateLabels(chart).filter((item) => !HIDDEN_SERIES.includes(item.text));
              const fontColor = items.length ? items[0].fontColor : Chart.defaults.color;
              zoneKinds.forEach((k) => items.push({ text: ADVICE_ZONES[k].label, fillStyle: ADVICE_ZONES[k].swatch,
                strokeStyle: 'transparent', lineWidth: 0, pointStyle: zoneSwatch(ADVICE_ZONES[k].swatch), hidden: false, fontColor }));
              return items;
            },
          },
        },
        tooltip: {
          filter: (item) => !HIDDEN_SERIES.includes(item.dataset.label),
          callbacks: {
            title: (items) => (items.length ? `За ${Math.round(items[0].parsed.x)} дн. до вылета` : ''),
            label: (item) => `${item.dataset.label}: ${fmt.money(item.parsed.y)}`,
          },
        },
        adviceZones: { zones: a.recommendation.zones || [] },
        adviceToday: { daysLeft },
      },
    },
    plugins: [adviceZonesPlugin, adviceTodayPlugin, adviceWhiteBg],
  });
}

function gaugeHtml(rec) {
  if (rec.gauge_position === null || rec.gauge_position === undefined) return '';
  const pos = Math.min(98, Math.max(2, rec.gauge_position));
  return `
    <div class="gauge" role="img" aria-label="Шкала цены: ${esc(rec.state_title)}">
      <div class="gauge-marker" style="left:${pos}%"><span>сейчас</span></div>
      <div class="gauge-bar"></div>
      <div class="gauge-labels">${GAUGE_LABELS.map(([k, t]) => `<span class="${rec.state === k ? 'active' : ''}">${t}</span>`).join('')}</div>
    </div>`;
}

/** «5 января» — дата без года и дня недели. */
function dayMonth(iso) {
  return new Date(String(iso).slice(0, 10) + 'T12:00:00').toLocaleDateString('ru-RU', { day: 'numeric', month: 'long' });
}

/** Форма слова после «по N»: «по 1 (21) наблюдению», «по 5 наблюдениям». */
function dative(n, one, many) {
  return n % 10 === 1 && n % 100 !== 11 ? one : many;
}

/** Вероятность в процентах: от 1 до 99 %. */
function probText(p) {
  return `${Math.max(1, Math.min(99, Math.round(Number(p) * 100)))} %`;
}

/** Изменение в процентах со знаком: «+8 %», «−3 %». */
function signedPct(v, digits = 0) {
  const n = Number(v);
  const r = digits ? Math.round(n * 10 ** digits) / 10 ** digits : Math.round(n);
  if (r === 0) return '0 %';
  return `${r > 0 ? '+' : '−'}${fmt.num(Math.abs(r))} %`;
}

function statTile(k, v, note) {
  return `<div class="stat"><div class="k">${k}</div><div class="v">${v}</div><div class="small muted">${note}</div></div>`;
}

function adviceTiles(a) {
  const rec = a.recommendation;
  const cur = a.current_price;
  let curNote;
  if (cur.kind === 'booking') {
    curNote = `тариф ${esc(cur.fare_code)} (${fmt.cls(cur.fare_class).toLowerCase()}) — как при бронировании`;
  } else {
    curNote = cur.kind === 'observed' ? `по данным мониторинга на ${fmt.date(cur.observed_on)}` : 'оценка по прогнозу';
  }
  const tiles = [statTile('Цена сейчас', fmt.money(cur.price), curNote)];
  const horizon = a.flight.days_left > 7 ? 'за неделю' : 'к вылету';
  if (rec.status === 'ok' && rec.action === 'wait') {
    tiles.push(statTile('Ожидаемая цена', fmt.money(rec.expected_min_price), `экономия ≈ ${fmt.money(rec.expected_saving_rub)} (${fmt.num(Math.round(Number(rec.expected_saving_pct)))} %)`));
    tiles.push(statTile('Когда покупать', `с ${dayMonth(rec.wait_until)}`, `через ${rec.wait_days} дн.`));
  } else if (rec.status === 'ok') {
    const ch = rec.expected_change_week_pct;
    const range = rec.expected_week_low_pct !== null
      ? `от ${signedPct(rec.expected_week_low_pct)} до ${signedPct(rec.expected_week_high_pct)} (80 %)` : 'ожидаемое изменение цены';
    tiles.push(statTile(a.flight.days_left > 7 ? 'Через неделю' : 'К вылету', ch === null ? '—' : signedPct(ch, 1), range));
  }
  if (rec.status === 'ok') {
    if (rec.state === 'rising' && rec.rise_probability !== null) {
      tiles.push(statTile('Вероятность роста', probText(rec.rise_probability), `цена вырастет хотя бы на 4 % ${horizon}`));
    } else if (rec.drop_probability_day !== null) {
      tiles.push(statTile('Вероятность снижения', probText(rec.drop_probability), 'цена снизится хотя бы на 4 % до вылета'));
    }
  }
  if (rec.action !== 'wait' && rec.best_days_from !== null && rec.best_days_from !== undefined) {
    const dates = rec.best_date_from ? `${fmt.date(rec.best_date_from).slice(0, 5)} — ${fmt.date(rec.best_date_to).slice(0, 5)}` : '';
    tiles.push(statTile('Лучший период покупки', `за ${rec.best_days_to}–${rec.best_days_from} дн.`, `до вылета${dates ? `: ${dates}` : ''}`));
  }
  return `<div class="grid advice-tiles">${tiles.join('')}</div>`;
}

/** Из чего складывается прогноз: поправки на дату вылета и уровень цены этого вылета. */
function factorsHtml(a) {
  const fc = a.forecast;
  if (!fc || a.flight.days_left < 0) return '';
  const items = [];
  if (fc.calendar.length) {
    items.push(`<li><b>Дата вылета:</b> ${fc.calendar.map((c) => `${esc(c.title)} ${signedPct(c.pct)}`).join(', ')}
      <span class="muted">к обычной цене</span></li>`);
  }
  if (fc.departure_level_pct !== null && fc.level_observations > 0) {
    const v = fc.departure_level_pct;
    const level = Math.abs(v) < 1 ? 'цена на уровне обычной' : `цена ${v > 0 ? 'выше' : 'ниже'} обычной на ${fmt.num(Math.abs(Math.round(v)))} %`;
    const n = fc.level_observations;
    items.push(`<li><b>Этот вылет:</b> ${level} (±${fmt.num(Math.round(fc.departure_level_sd_pct))} %)
      <span class="muted">— по ${fmt.num(n)} ${dative(n, 'наблюдению', 'наблюдениям')} цены</span></li>`);
  }
  if (fc.half_life_days) {
    items.push(`<li><b>Свежие данные важнее:</b> вес наблюдения уменьшается вдвое за ${fc.half_life_days} дней</li>`);
  }
  if (!items.length) return '';
  return `<div class="advice-factors"><div class="k">Из чего складывается прогноз</div><ul>${items.join('')}</ul></div>`;
}

function adviceHtml(a) {
  const rec = a.recommendation;
  const f = a.flight;
  const left = f.days_left < 0 ? 'рейс выполнен' : f.days_left === 0 ? 'вылет сегодня' : `до вылета ${f.days_left} дн.`;
  return `
    <p class="advice-flight"><span class="mono">${esc(f.flight_number)}</span> · ${esc(f.airline)} · ${esc(f.origin_city)} (${esc(f.origin)}) → ${esc(f.destination_city)} (${esc(f.destination)})
      <br><span class="muted">Вылет ${fmt.dateLong(f.departure)}, ${fmt.time(f.departure)} · ${left}</span></p>
    <div class="verdict verdict-${esc(rec.state)}">
      <div class="verdict-icon">${ADVICE_ICONS[rec.state] || '?'}</div>
      <div><div class="verdict-title">${esc(rec.headline)}</div><div class="verdict-text">${esc(rec.text)}</div></div>
    </div>
    ${gaugeHtml(rec)}
    ${adviceTiles(a)}
    ${factorsHtml(a)}
    <div class="card-head" style="margin:18px 0 6px"><h3>Цена рейса по дням до вылета</h3>
      <button class="btn btn-ghost btn-sm" type="button" data-save-png title="Сохранить график в файл PNG">⤓ Сохранить PNG</button></div>
    <div class="chart-box advice-chart"><canvas aria-label="График цены рейса по дням до вылета" role="img"></canvas></div>
    <p class="small muted" style="margin:10px 0 0">${esc(a.scope_title)}: ${fmt.num(a.summary.observations)} наблюдений цен эконом-класса
      за ${fmt.date(a.summary.first_observation)} — ${fmt.date(a.summary.last_observation)} по ${fmt.num(a.summary.departure_dates)} ${dative(a.summary.departure_dates, 'дате', 'датам')} вылета.
      ${a.forecast ? `Прогноз — модель временного ряда цены: обычная цена рейса по дням до вылета × поправка на дату вылета ×
      уровень цены этого вылета (фильтр Калмана). Оценено по истории: случайные колебания цены ±${fmt.num(a.forecast.noise_pct)} %,
      за месяц цена отдельного вылета смещается в среднем на ±${fmt.num(a.forecast.drift_month_pct)} %. ` : ''}
      ${a.scaled_to_booking
    ? `Цены на графике приведены к цене выбранного тарифа: форма кривой — по данным мониторинга цен из внешних источников,
      уровень — по текущей цене тарифа ${esc(a.current_price.fare_code)} (${fmt.money(a.current_price.price)}; по данным мониторинга сейчас —
      ${fmt.money(a.current_price.market_price)}). Ожидаемые цены и экономия — оценка.`
    : 'Это данные мониторинга цен из внешних источников: они показывают, как обычно меняется цена рейса.'}
      Рекомендация носит справочный характер.</p>`;
}

/**
 * Открывает окно «Когда лучше купить?».
 * @param {Array<{flight_id:number,label:string}>} flights  рейсы маршрута (для пересадок — несколько)
 */
async function openPriceAdvice(flights) {
  const tabs = flights.length > 1
    ? `<div class="pax-tabs advice-tabs">${flights.map((f, i) => `<button type="button" class="pax-tab ${i === 0 ? 'active' : ''}" data-i="${i}">${esc(f.label)}</button>`).join('')}</div>`
    : '';
  const query = (f) => (f.fare_id ? `?fare_id=${encodeURIComponent(f.fare_id)}` : '');
  const { el, close } = openModal(`
    <div class="card-head" style="margin-bottom:6px"><h2>Когда лучше купить?</h2>
      <button class="btn btn-ghost btn-sm" type="button" data-close aria-label="Закрыть">✕</button></div>
    ${tabs}<div class="advice-body">${spinner()}</div>`, 'modal-wide');
  $('[data-close]', el).addEventListener('click', close);
  const body = $('.advice-body', el);
  let seq = 0;

  const show = async (index) => {
    const mine = ++seq;
    body.innerHTML = spinner();
    try {
      const [a] = await Promise.all([api(`/api/flights/${flights[index].flight_id}/price-advice${query(flights[index])}`), loadChartJs()]);
      if (mine !== seq || !document.body.contains(el)) return;
      body.innerHTML = adviceHtml(a);
      drawAdviceChart($('canvas', body), a);
      $('[data-save-png]', body).addEventListener('click', () => {
        const chart = adviceChart;
        chart.options.plugins.title.display = true;
        chart.update('none');
        chart.canvas.toBlob((blob) => {
          chart.options.plugins.title.display = false;
          if (chart === adviceChart) chart.update('none');
          const link = document.createElement('a');
          link.href = URL.createObjectURL(blob);
          link.download = `price-advice_${a.flight.flight_number}_${String(a.flight.departure).slice(0, 10)}.png`;
          document.body.appendChild(link); link.click(); link.remove();
          setTimeout(() => URL.revokeObjectURL(link.href), 2000);
          toast('График сохранён в PNG', 'success');
        }, 'image/png');
      });
    } catch (err) {
      if (mine !== seq) return;
      const noData = err.body && err.body.code === 'no_data';
      body.innerHTML = `<div class="empty"><div class="big">${esc(noData ? 'Нет данных' : (err.detail || err.message))}</div>${noData
        ? 'По этому рейсу и его маршруту ещё не накоплена статистика цен. Она появится после сбора данных парсером.' : ''}</div>`;
    }
  };
  $$('.advice-tabs .pax-tab', el).forEach((btn) => btn.addEventListener('click', () => {
    $$('.advice-tabs .pax-tab', el).forEach((b) => b.classList.toggle('active', b === btn));
    show(Number(btn.dataset.i));
  }));
  show(0);
}
