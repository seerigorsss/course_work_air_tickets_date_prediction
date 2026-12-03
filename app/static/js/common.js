/**
 * Общие функции веб-интерфейса: обращение к API, состояние входа,
 * форматирование значений, уведомления, подсказки справочной системы.
 */
'use strict';

/* ---------------------------------------------------------------------------
 *  Хранение сессии (токен в localStorage, с защитой от недоступности хранилища)
 * ------------------------------------------------------------------------- */
const Auth = {
  _get(key) { try { return window.localStorage.getItem(key); } catch (e) { return null; } },
  _set(key, value) { try { window.localStorage.setItem(key, value); } catch (e) { /* хранилище недоступно */ } },
  _del(key) { try { window.localStorage.removeItem(key); } catch (e) { /* хранилище недоступно */ } },
  get token() { return this._get('at_token'); },
  get role() { return this._get('at_role'); },
  get name() { return this._get('at_name'); },
  save(data) { this._set('at_token', data.access_token); this._set('at_role', data.role); this._set('at_name', data.display_name); },
  clear() { ['at_token', 'at_role', 'at_name'].forEach((k) => this._del(k)); },
  is(role) { return Boolean(this.token) && this.role === role; },
};

/** Ошибка API с HTTP-статусом и сообщением сервера. */
class ApiError extends Error {
  constructor(status, detail, body) { super(detail); this.status = status; this.detail = detail; this.body = body; }
}

/**
 * Запрос к JSON-API.
 * @param {string} path  путь, например /api/flights/search
 * @param {object} opts  method, body (объект → JSON), query (объект параметров)
 */
async function api(path, opts = {}) {
  const url = new URL(path, window.location.origin);
  Object.entries(opts.query || {}).forEach(([k, v]) => {
    if (v === undefined || v === null || v === '') return;
    if (Array.isArray(v)) v.forEach((x) => url.searchParams.append(k, x)); else url.searchParams.set(k, v);
  });
  const headers = { Accept: 'application/json' };
  if (opts.body !== undefined) headers['Content-Type'] = 'application/json';
  if (Auth.token) headers.Authorization = `Bearer ${Auth.token}`;
  let response;
  try {
    response = await fetch(url, { method: opts.method || 'GET', headers, body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined });
  } catch (e) {
    throw new ApiError(0, 'Сервер недоступен. Проверьте подключение к сети');
  }
  const text = await response.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch (e) { data = { detail: text }; }
  if (!response.ok) {
    if (response.status === 401 && Auth.token) Auth.clear();
    throw new ApiError(response.status, (data && data.detail) || `Ошибка ${response.status}`, data);
  }
  return data;
}

/** Перенаправляет на страницу входа, если пользователь не вошёл с нужной ролью. */
function requireRole(role) {
  if (Auth.is(role)) return true;
  const next = encodeURIComponent(window.location.pathname + window.location.search);
  window.location.href = `/login?next=${next}${role === 'admin' ? '&role=admin' : ''}`;
  return false;
}

/* ---------------------------------------------------------------------------
 *  Форматирование
 * ------------------------------------------------------------------------- */
const fmt = {
  money(value, currency = 'RUB') {
    const n = Number(value || 0);
    try {
      return new Intl.NumberFormat('ru-RU', { style: 'currency', currency, maximumFractionDigits: currency === 'RUB' ? 0 : 2 }).format(n);
    } catch (e) { return `${n.toFixed(2)} ${currency}`; }
  },
  num(value, digits = 0) { return new Intl.NumberFormat('ru-RU', { maximumFractionDigits: digits }).format(Number(value || 0)); },
  date(iso) { if (!iso) return '—'; const [y, m, d] = String(iso).slice(0, 10).split('-'); return `${d}.${m}.${y}`; },
  time(iso) { return iso ? String(iso).slice(11, 16) : '—'; },
  dateLong(iso) {
    if (!iso) return '—';
    const d = new Date(String(iso).slice(0, 10) + 'T12:00:00');
    return d.toLocaleDateString('ru-RU', { day: 'numeric', month: 'short', weekday: 'short' });
  },
  /** Дата-время с часовым поясом (моменты) — в местном времени браузера. */
  moment(iso) { return iso ? new Date(iso).toLocaleString('ru-RU', { dateStyle: 'short', timeStyle: 'short' }) : '—'; },
  duration(min) { const h = Math.floor(min / 60); const m = min % 60; return h ? `${h} ч ${m ? m + ' мин' : ''}`.trim() : `${m} мин`; },
  stops(n) { return n === 0 ? 'Прямой' : n === 1 ? '1 пересадка' : `${n} пересадки`; },
  bytes(n) { return n > 1048576 ? `${(n / 1048576).toFixed(1)} МБ` : `${Math.ceil(n / 1024)} КБ`; },
  cls(c) { return { Economy: 'Эконом', Business: 'Бизнес', First: 'Первый' }[c] || c || 'Любой'; },
};

const STATUS_TITLES = { pending: 'Ожидает оплаты', confirmed: 'Подтверждено', cancelled: 'Отменено',
  success: 'Успешно', failed: 'Неуспешно', refunded: 'Возврат', running: 'Выполняется', interrupted: 'Прерван', partial: 'С ошибками' };
const METHOD_TITLES = { card: 'Банковская карта', sbp: 'СБП', transfer: 'Банковский перевод', cash: 'Наличные' };

/** Экранирование HTML для безопасной вставки строк в разметку. */
function esc(value) {
  return String(value === undefined || value === null ? '' : value)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function badge(status, title) { return `<span class="badge badge-${esc(status)}">${esc(title || STATUS_TITLES[status] || status)}</span>`; }
function helpTip(text) { return `<span class="help-tip" tabindex="0" data-tip="${esc(text)}">?</span>`; }

/* ---------------------------------------------------------------------------
 *  Уведомления и вспомогательные элементы
 * ------------------------------------------------------------------------- */
function toast(message, type = 'info', ms = 4500) {
  const root = document.getElementById('toast-root');
  if (!root) return;
  const node = document.createElement('div');
  node.className = `toast ${type}`;
  node.textContent = message;
  root.appendChild(node);
  setTimeout(() => node.remove(), ms);
}

function showError(err) { toast(err && err.detail ? err.detail : String(err), 'error', 6500); }

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
const spinner = () => '<div class="spinner" role="status" aria-label="Загрузка"></div>';
const qs = () => new URLSearchParams(window.location.search);

/** Модальное окно с произвольным содержимым; возвращает элемент окна и функцию закрытия. */
function openModal(html, extraClass = '') {
  const backdrop = document.createElement('div');
  backdrop.className = 'modal-backdrop';
  backdrop.innerHTML = `<div class="modal ${extraClass}" role="dialog" aria-modal="true">${html}</div>`;
  document.body.appendChild(backdrop);
  const close = () => backdrop.remove();
  backdrop.addEventListener('click', (e) => { if (e.target === backdrop) close(); });
  document.addEventListener('keydown', function onKey(e) { if (e.key === 'Escape') { close(); document.removeEventListener('keydown', onKey); } });
  return { el: backdrop.querySelector('.modal'), close };
}

/**
 * Кнопка с подтверждением в два нажатия (без системных диалогов):
 * первое нажатие меняет надпись, второе в течение 4 секунд выполняет действие.
 */
function confirmButton(btn, action, confirmText = 'Нажмите ещё раз для подтверждения') {
  const original = btn.textContent;
  let armed = false;
  btn.addEventListener('click', async () => {
    if (!armed) {
      armed = true; btn.textContent = confirmText;
      setTimeout(() => { armed = false; btn.textContent = original; }, 4000);
      return;
    }
    armed = false; btn.disabled = true;
    try { await action(); } finally { btn.disabled = false; btn.textContent = original; }
  });
}

/** Заполняет datalist городами и аэропортами системы (выбор из списка, ТЗ п. 4.1.2.1). */
async function fillPlacesDatalist(id) {
  const list = document.getElementById(id);
  if (!list || list.dataset.loaded) return;
  try {
    const cities = await api('/api/cities');
    const airports = await api('/api/airports');
    const names = Object.fromEntries(airports.map((a) => [a.iata_code, a.name]));
    list.innerHTML = cities.map((c) => {
      const items = [`<option value="${esc(c.city)}">${esc(c.country)}, все аэропорты</option>`];
      if (c.airports.length > 1 || c.airports[0]) {
        c.airports.forEach((code) => items.push(`<option value="${esc(c.city)} (${esc(code)})">${esc(names[code] || '')}</option>`));
      }
      return items.join('');
    }).join('');
    list.dataset.loaded = '1';
  } catch (e) { /* список не обязателен для работы формы */ }
}

/** Скачивание текстового файла (CSV-выгрузка отчётов). */
function downloadText(filename, text, mime = 'text/csv;charset=utf-8') {
  const blob = new Blob(['﻿' + text], { type: mime });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

/* ---------------------------------------------------------------------------
 *  Шапка: состояние входа и пункты меню по ролям
 * ------------------------------------------------------------------------- */
function renderUserbox() {
  const box = document.getElementById('userbox');
  if (!box) return;
  if (Auth.token) {
    const roleTitle = Auth.role === 'admin' ? 'админ' : 'покупатель';
    box.innerHTML = `<span>${esc(Auth.name || '')}</span><span class="role">${roleTitle}</span><a href="#" id="logout">Выйти</a>`;
    $('#logout').addEventListener('click', (e) => { e.preventDefault(); Auth.clear(); window.location.href = '/'; });
  } else {
    box.innerHTML = '<a href="/login">Войти</a><a href="/register">Регистрация</a>';
  }
  $$('[data-auth]').forEach((node) => { node.classList.toggle('hidden', node.dataset.auth !== Auth.role || !Auth.token); });
  $$('.nav a').forEach((a) => {
    const path = a.getAttribute('href');
    if (path === '/' ? window.location.pathname === '/' : window.location.pathname.startsWith(path)) a.classList.add('active');
  });
}

document.addEventListener('DOMContentLoaded', renderUserbox);
