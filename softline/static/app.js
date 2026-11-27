'use strict';

const paths = {
  menu: '<path d="M3 6h18M3 12h18M3 18h18"/>',
  search: '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 4 4"/>',
  user: '<circle cx="12" cy="8" r="3.5"/><path d="M5 21v-2a7 7 0 0 1 14 0v2"/>',
  heart: '<path d="M20.8 5.7a5.1 5.1 0 0 0-7.2 0L12 7.3l-1.6-1.6a5.1 5.1 0 1 0-7.2 7.2L12 21l8.8-8.1a5.1 5.1 0 0 0 0-7.2Z"/>',
  cart: '<path d="M2 3h3l3 12h11l3-9H6"/><circle cx="9" cy="20" r="1"/><circle cx="18" cy="20" r="1"/>',
  tag: '<path d="M3 3h8l10 10-8 8L3 11zM7 7h.01"/>',
  mail: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3 7 9 7 9-7"/>',
  external: '<path d="M12 5h7v7M19 5l-9 9M8 5H5v14h14v-3"/>',
  card: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M3 10h18M7 15h3"/>',
  key: '<path d="M14 14a5 5 0 1 0-4-4L3 17v4h4v-3h3l4-4Z"/>',
  book: '<rect x="5" y="3" width="14" height="18" rx="2"/><path d="M9 8h6m-6 4h6m-6 5h4"/>',
  bell: '<path d="M18 9a6 6 0 1 0-12 0c0 6-3 6-3 8h18c0-2-3-2-3-8m-8 11a2 2 0 0 0 4 0"/>',
  calendar: '<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M7 3v4m10-4v4M3 10h18"/>',
  grid: '<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/>',
  store: '<path d="M4 10v10h16V10M3 10l2-6h14l2 6M3 10a3 3 0 0 0 6 0 3 3 0 0 0 6 0 3 3 0 0 0 6 0M9 20v-5h6v5"/>',
  home: '<path d="m3 10 9-7 9 7v10a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1z"/><path d="M9 21v-7h6v7"/>',
  package: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 9h18M9 13h6"/>',
  sparkles: '<path d="M12 3c.8 5.2 3.8 8.2 9 9-5.2.8-8.2 3.8-9 9-.8-5.2-3.8-8.2-9-9 5.2-.8 8.2-3.8 9-9Z"/><path d="M19 2v4m-2-2h4M5 18v4m-2-2h4"/>',
  sliders: '<path d="M4 7h4m4 0h8M4 17h9m4 0h3M8 4v6m9 4v6"/>',
  chevron: '<path d="m9 6 6 6-6 6"/>',
  down: '<path d="m6 9 6 6 6-6"/>',
  shield: '<path d="M12 22s7-3 7-8.5V5l-7-3-7 3v8.5C5 19 12 22 12 22z"/><path d="m9 12 2 2 4-4"/>',
  database: '<ellipse cx="12" cy="5" rx="7.5" ry="3"/><path d="M4.5 5v14a7.5 3 0 0 0 15 0V5M4.5 12a7.5 3 0 0 0 15 0"/>',
  lock: '<rect x="5" y="10" width="14" height="11" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3m-4 4v3"/>',
  compare: '<path d="M3 5h18M12 5v14m-5 1h10M5 5l-3 8h6L5 5Zm14 0-3 8h6l-3-8Z"/>',
  x: '<path d="m6 6 12 12M18 6 6 18"/>',
  send: '<path d="m22 2-7 20-4-9-9-4 20-7ZM22 2 11 13"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5m0-8h.01"/>',
  refresh: '<path d="M20 7a8 8 0 1 0 0 10M20 3v5h-5"/>',
};

function icon(name, size = 19) {
  return `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths[name] ?? ''}</svg>`;
}
function escape(value) {
  return String(value).replace(/[&<>"']/g, (character) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[character]);
}

const main = document.querySelector('#main');
const assistant = document.querySelector('#assistant');
const messages = document.querySelector('#messages');
const suggestions = document.querySelector('#suggestions');
const settings = document.querySelector('#settings');
const profileSelect = document.querySelector('#profile-select');
const scenarioSelect = document.querySelector('#scenario-select');
const settingsSave = document.querySelector('#settings-form button[type="submit"]');
const details = document.querySelector('#details');
const announcements = document.querySelector('#announcements');

const state = {
  profiles: [], profile: null, decision: null, busy: false, error: '', notice: '', refresh: false,
  conversation: [], contextOffer: null, pending: null, lastFailure: null,
};
let lastAssistantTrigger;
let observer;
let reported = new Set();

const relations = {
  dependent_addon: 'Совместимое дополнение', compatibility: 'Совместимое дополнение',
  compatible_addon: 'Совместимое дополнение', independent_addon: 'Дополняет покупку',
  complement: 'Дополняет покупку', standalone_addon: 'Дополняет покупку', upgrade: 'Обновление', renewal: 'Продление',
};
const rejections = {
  missing_offer: 'Оффер отсутствует в каталоге', offer_not_found: 'Оффер отсутствует в каталоге',
  ambiguous_offer: 'Неоднозначное соответствие каталогу', ambiguous_match: 'Неоднозначное соответствие каталогу',
  unconfirmed_match: 'Соответствие оффера не подтверждено',
  already_purchased: 'Уже куплено', already_bought: 'Уже куплено', possible_already_bought: 'Возможно, товар уже куплен',
  unavailable: 'Товар недоступен', unknown_availability: 'Доступность товара не подтверждена',
  invalid_price: 'Цена не подтверждена', unconfirmed_price: 'Цена не подтверждена',
  unknown_applicability: 'Применимость не подтверждена', wrong_organization_type: 'Для другого типа клиента',
  wrong_client_type: 'Для другого типа клиента', unknown_client_type: 'Тип клиента не подтверждён',
  unknown_organization_type: 'Тип организации не подтверждён',
  missing_evidence: 'Связь с покупкой не подтверждена', unverified_relation: 'Связь с покупкой не подтверждена',
  missing_offer_snapshot: 'Нет снимка условий', stale_snapshot: 'Снимок каталога устарел',
  incompatible: 'Товар несовместим с покупкой',
  unknown_compatibility: 'Совместимость не подтверждена', incompatible_release: 'Несовместимая версия',
  incompatible_platform: 'Несовместимая платформа', duplicate_item: 'Повтор товара',
  stale_offer: 'Условия изменились или недоступны',
};
const organizationTypes = { legal_entity: 'Юридическое лицо', individual: 'Физическое лицо', sole_proprietor: 'ИП' };
const offers = () => state.decision?.offers ?? [];
const accountSections = {
  billing: ['Счета и платежи', 'card', 'Счета и данные об оплате недоступны в демо-кабинете.'],
  keys: ['Ключи и дистрибутивы', 'key', 'В демо-профиле нет ключей и файлов для скачивания.'],
  trials: ['Пробные лицензии', 'tag', 'В демо-профиле нет пробных лицензий.'],
  contacts: ['Контакты', 'book', 'Свяжитесь с магазином по телефону или электронной почте.', 'https://store.softline.ru/contacts/', 'Контакты магазина'],
  notifications: ['Уведомления', 'bell', 'Новых уведомлений нет.'],
  subscriptions: ['Подписки', 'calendar', 'В демо-профиле нет активных подписок.'],
  favorites: ['Избранное', 'heart', 'Избранное покупателя доступно в интернет-магазине.', 'https://store.softline.ru/', 'Открыть магазин'],
  cart: ['Корзина', 'cart', 'Оформление покупок доступно в интернет-магазине.', 'https://store.softline.ru/catalog/', 'Открыть каталог'],
};

function usageText(calls) {
  if (!Array.isArray(calls)) return 'расход токенов неизвестен';
  if (!calls.length) return 'без вызова модели';
  let input = 0;
  let output = 0;
  for (const call of calls) {
    if (!call || ![call.prompt_tokens, call.completion_tokens]
      .every((value) => Number.isInteger(value) && value >= 0)) return 'расход токенов известен частично';
    input += call.prompt_tokens;
    output += call.completion_tokens;
  }
  return `${input.toLocaleString('ru-RU')} токенов на входе · ${output.toLocaleString('ru-RU')} на выходе`;
}

function offerPrice(offer) {
  return money(offer.amount, offer.currency) + (offer.amountUnit === 'address' ? ' за адрес' : '');
}

function money(amount, currency, maximumFractionDigits = 2) {
  if (!Number.isFinite(amount) || !/^[A-Z]{3}$/.test(currency)) return 'Не указана';
  return new Intl.NumberFormat('ru-RU', {
    style: 'currency', currency, minimumFractionDigits: 0, maximumFractionDigits,
  }).format(amount);
}

function dateText(value) {
  const date = value ? new Date(value) : null;
  return date && Number.isFinite(date.getTime())
    ? new Intl.DateTimeFormat('ru-RU', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'Europe/Moscow' }).format(date)
    : 'Дата не указана';
}

function sourceLink(value) {
  const url = backend.source(value);
  return url ? `<a class="source-link" href="${escape(url)}" target="_blank" rel="noopener noreferrer">Источник</a>` : '';
}

function currentPage() {
  const page = location.hash.slice(1).split('?')[0];
  return ['orders', 'recommendations', 'search'].includes(page) || Object.hasOwn(accountSections, page) ? page : 'overview';
}

function accountTiles() {
  const count = state.profile?.purchases?.length;
  return `<nav class="account-tiles" aria-label="Быстрый доступ">
    <a class="account-tile" href="#orders">
      <span class="tile-icon">${icon('grid', 22)}</span>
      <span><strong>Продукты</strong><small>${count === undefined ? 'История покупок' : `Позиций в истории — ${count}`}</small></span>
      ${icon('chevron', 16)}
    </a>
    <a class="account-tile" href="#keys">
      <span class="tile-icon">${icon('key', 22)}</span>
      <span><strong>Ключи и дистрибутивы</strong><small>Лицензии и файлы для скачивания</small></span>
      ${icon('chevron', 16)}
    </a>
  </nav>`;
}

function button(action, label, iconName, style = '', id = '') {
  return `<button class="button ${style}" type="button" data-action="${action}" ${id ? `data-id="${escape(id)}"` : ''}>${iconName ? icon(iconName, 16) : ''}${escape(label)}</button>`;
}

function emptyState(title, text, iconName, action = '') {
  return `<div class="empty"><span data-icon="${iconName}">${icon(iconName, 25)}</span>
    <h3>${escape(title)}</h3><p>${escape(text)}</p>${action}</div>`;
}

function offerCard(offer) {
  const type = relations[offer.relation] ?? 'Связь с покупкой';
  const visual = offer.itemId == null ? 'catalog' : ['dependent_addon', 'compatibility', 'compatible_addon'].includes(offer.relation) ? 'compatible' : 'complement';
  const visualIcon = { catalog: 'grid', compatible: 'lock', complement: 'package' }[visual];
  return `<article class="offer" data-offer-ref="${escape(offer.id)}">
    <div class="offer-visual ${visual}" aria-hidden="true">
      <span class="offer-emblem">${icon(visualIcon, 38)}</span>
    </div>
    <div class="offer-top"><span class="offer-kind">${escape(type)}</span>
      ${offer.itemId == null ? '<span class="catalog-badge">Из каталога</span>' : ''}
    </div>
    <h3>${escape(offer.name)}</h3>
    ${offer.sku ? `<p class="offer-detail">Артикул ${escape(offer.sku)}</p>` : ''}
    <p class="reason">${icon('sparkles', 15)}<span>${escape(offer.reason)}</span></p>
    <div class="offer-bottom">
      <div class="price-line"><span class="price">${offerPrice(offer)}</span><span class="availability">Доступно</span></div>
      <div class="offer-actions">
        ${button('why', 'Почему?', 'sparkles', 'outline-accent', offer.id)}
        ${button('offer', 'Подробнее', '', '', offer.id)}
      </div>
    </div>
  </article>`;
}

function recommendationPanel(fullPage) {
  const compare = offers().length > 1 ? button('compare', 'Сравнить варианты', 'compare') : '';
  const helper = !fullPage ? button('assistant', 'Открыть помощника', 'sparkles', 'outline-accent') : '';
  const retry = button('refresh', 'Повторить', 'refresh');
  let content;
  if (state.busy) {
    content = emptyState('Загружаем рекомендации…', 'Проверяем предложения для профиля.', 'sparkles');
  } else if (state.error) {
    content = emptyState('Не удалось загрузить рекомендации', 'Проверьте, что сервер кабинета запущен, и повторите запрос.', 'info', retry);
  } else if (offers().length) {
    content = `<div class="offer-grid">${offers().map(offerCard).join('')}</div>`;
  } else {
    content = emptyState('Пока нет подходящих предложений', 'Здесь появятся товары, которые подходят к вашим покупкам.', 'sparkles');
  }
  const update = state.refresh ? button('refresh', 'Обновить', 'refresh') : '';
  return `<section class="panel recommendation-panel" aria-label="Рекомендации">
    ${!fullPage || compare ? `<div class="section-heading">
      ${fullPage ? '<span></span>' : '<div><h1>Вам может подойти</h1><p>Рекомендации по вашей истории покупок</p></div>'}
      <div class="section-actions">${compare}${helper}</div>
    </div>` : ''}
    ${state.notice ? `<div class="notice" role="status">${icon('info', 17)}<span>${escape(state.notice)}</span>${update}</div>` : ''}
    ${content}
  </section>`;
}

function ordersPanel(fullPage, query = '') {
  const purchases = state.profile?.purchases;
  let rows;
  if (!purchases) {
    rows = state.busy ? emptyState('Загружаем покупки…', '', 'package')
      : emptyState('Не удалось загрузить покупки', 'Повторите подключение к серверу.', 'info', button('refresh', 'Повторить', 'refresh'));
  } else if (!purchases.length) {
    rows = emptyState('Покупок пока нет', 'В этом профиле нет истории покупок.', 'package');
  } else {
    rows = purchases.map((purchase, index) => {
      if (query && !matchesQuery(query, purchase.name, purchase.item_id, purchase.sku)) return '';
      return `
      <button class="order-row" type="button" data-action="order" data-id="${index}">
        <span class="order-icon">${icon('package', 20)}</span>
        <span class="order-main"><strong>${escape(purchase.name || purchase.item_id)}</strong>
        <small>${escape([purchase.release && `Версия ${purchase.release}`, purchase.platform].filter(Boolean).join(' · '))}</small></span>
        <span data-icon="chevron">${icon('chevron', 17)}</span>
      </button>`;
    }).join('');
    rows = rows ? `<div class="orders">${rows}</div>` : emptyState('Покупки не найдены', 'Попробуйте другое название или артикул.', 'search');
  }
  return `<section class="panel" aria-label="Покупки">
    ${fullPage ? '' : '<div class="section-heading"><h2>История покупок</h2><a class="link-button" href="#orders">Все покупки</a></div>'}
    ${rows}
  </section>`;
}

function matchesQuery(query, ...values) {
  return values.some((value) => String(value ?? '').toLocaleLowerCase('ru').includes(query));
}

function searchPage() {
  const term = new URLSearchParams(location.hash.split('?')[1]).get('q')?.trim() ?? '';
  const query = term.toLocaleLowerCase('ru');
  const matches = query ? offers().filter((offer) => matchesQuery(query, offer.name, offer.sku)) : [];
  const results = matches.length ? `<div class="offer-grid">${matches.map(offerCard).join('')}</div>`
    : emptyState('Рекомендации не найдены', 'Попробуйте другое название или артикул.', 'search');
  return `<div class="page-intro"><h1>Поиск по кабинету</h1><p>${escape(term)}</p></div>
    <section class="panel" aria-label="Результаты среди рекомендаций">
      <div class="section-heading"><h2>Рекомендации</h2></div>${results}
    </section>${ordersPanel(false, query)}`;
}

function accountSection(page) {
  const [title, glyph, description, url, label] = accountSections[page];
  const message = page === 'notifications' && state.notice ? state.notice : description;
  const link = url ? `<a class="button" href="${url}">${label}</a>` : '';
  return `<div class="page-intro"><h1>${title}</h1></div>
    <section class="account-section"><span class="tile-icon">${icon(glyph, 22)}</span>
    <p>${escape(message)}</p>${link}</section>`;
}

function graphPanel() {
  const graph = state.decision?.graph;
  if (!graph?.edges?.length) return '';
  const labels = new Map(graph.nodes.map(({ id, label }) => [id, label]));
  return `<details class="panel graph"><summary>Граф связей и причины исключений</summary>
    <ul>${graph.edges.map((edge) => {
      const reason = edge.accepted ? relations[edge.label] ?? 'Подтверждённая связь'
        : rejections[edge.reason_code] ?? 'Не прошло проверку';
      return `<li><strong>${escape(labels.get(edge.from) ?? edge.from)} → ${escape(labels.get(edge.to) ?? edge.to)}</strong>
        <p>${escape(reason)} ${sourceLink(edge.source_url)}</p></li>`;
    }).join('')}</ul></details>`;
}

function renderPage() {
  const page = currentPage();
  document.querySelectorAll('[data-nav]').forEach((link) => {
    if (link.dataset.nav === page) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  });
  document.querySelector('.sidebar-account').innerHTML =
    `<span class="avatar">${escape(state.profile?.group ?? 'ЛК')}</span>
    <b>${escape(state.profile?.name ?? 'Личный кабинет')}</b>
    <small>${escape(organizationTypes[state.profile?.organization_type] ?? 'Демо-режим')}</small>`;
  if (page === 'orders') {
    main.innerHTML = `<div class="page-intro"><h1>История покупок</h1>
      <p>${escape(state.profile?.name ?? 'Личный кабинет')}</p></div>${ordersPanel(true)}`;
  } else if (page === 'recommendations') {
    main.innerHTML = `<div class="page-intro"><h1>Рекомендации</h1>
      <p>Предложения с учётом ваших покупок</p></div>${recommendationPanel(true)}${graphPanel()}`;
  } else if (page === 'search') {
    main.innerHTML = searchPage();
  } else if (Object.hasOwn(accountSections, page)) {
    main.innerHTML = accountSection(page);
  } else {
    main.innerHTML = `${accountTiles()}${recommendationPanel(false)}${ordersPanel(false)}`;
  }
  watchImpressions();
}

function watchImpressions() {
  observer?.disconnect();
  const decision = state.decision;
  if (!decision || assistant.open || settings.open || details.open) return;
  observer = new IntersectionObserver((entries) => {
    if (decision !== state.decision || assistant.open || settings.open || details.open) return;
    const refs = entries.filter((entry) => entry.isIntersecting && entry.intersectionRatio >= .5)
      .map((entry) => entry.target.dataset.offerRef).filter((ref) => !reported.has(ref));
    if (!refs.length) return;
    refs.forEach((ref) => reported.add(ref));
    backend.impressions(decision.id, refs).catch(() => {
      if (decision === state.decision) refs.forEach((ref) => reported.delete(ref));
    });
  }, { threshold: .5 });
  document.querySelectorAll('[data-offer-ref]').forEach((card) => observer.observe(card));
}

function openDetails(title, subtitle, content) {
  details.innerHTML = `<header class="dialog-header"><div><h2 id="order-title">${escape(title)}</h2>
    <p>${escape(subtitle)}</p></div><button class="icon-button" data-action="close" aria-label="Закрыть детали" type="button">${icon('x')}</button>
    </header><div class="order-details">${content}</div>`;
  details.showModal();
  watchImpressions();
}

function showOrder(index) {
  const purchase = state.profile?.purchases?.[Number(index)];
  if (!purchase) return;
  openDetails(purchase.name || purchase.item_id, 'Купленная позиция', [
    purchase.release && `<div class="order-sum"><strong>Версия</strong><span>${escape(purchase.release)}</span></div>`,
    purchase.platform && `<div class="order-sum"><strong>Платформа</strong><span>${escape(purchase.platform)}</span></div>`,
  ].filter(Boolean).join(''));
}

function showOffer(id) {
  const offer = offers().find((item) => item.id === id);
  if (!offer) return;
  openDetails(offer.name, relations[offer.relation] ?? 'Рекомендация',
    `<p>${escape(offer.reason)}</p>
    <div class="order-sum"><strong>Цена</strong><span>${offerPrice(offer)}</span></div>
    <p class="offer-detail">Проверено ${escape(dateText(offer.checkedAt))} · ${sourceLink(offer.source)}</p>`);
}

function renderChat() {
  const focusedOffer = offers().find(({ id }) => id === state.contextOffer);
  document.querySelector('#assistant-context').textContent = focusedOffer?.name ?? 'Консультация по рекомендациям';
  const conversation = state.conversation.length ? state.conversation : [{
    text: offers().length ? 'Выберите предложение, чтобы узнать, почему оно подходит, или сравните варианты.'
      : 'Сейчас нет доступных предложений для объяснения или сравнения.',
  }];
  messages.innerHTML = conversation.map((entry) => `
    <div class="bubble ${entry.role === 'user' ? 'user' : ''}"><p>${escape(entry.text)}</p>
    ${entry.sources?.length ? `<details><summary>Подтверждающие факты</summary>
      ${entry.sources.map(({ name, reason, source }) => `<p><strong>${escape(name)}</strong><br>${escape(reason)} ${sourceLink(source)}</p>`).join('')}</details>` : ''}
    ${entry.status === 'ok' ? `<small>${entry.fallback ? 'Серверный шаблон' : 'Ответ агента'} · Стоимость: ${money(entry.cost?.amount, entry.cost?.currency, 10)}
      ${Number.isFinite(entry.latency) ? ` · ${escape(entry.latency)} мс` : ''}<br>${escape(usageText(entry.usage))}<br>Проверено ${escape(dateText(entry.checkedAt))}</small>` : ''}
    </div>`).join('') + (state.pending ? '<div class="bubble pending" role="status">Проверяем условия и факты…</div>' : '');
  messages.scrollTop = messages.scrollHeight;
  const offer = focusedOffer ?? offers()[0];
  suggestions.innerHTML = state.pending || state.busy ? '' : [
    offer ? button('why', 'Почему это предложение?', '', '', offer.id) : '',
    offers().length > 1 ? button('compare', 'Сравнить варианты', '') : '',
    state.refresh || state.error ? button('refresh', 'Обновить рекомендации', 'refresh') : '',
    state.lastFailure && offers().some(({ id }) => id === state.lastFailure.id) ? button('retry-agent', 'Повторить запрос', 'refresh') : '',
  ].join('');
}

function openAssistant(trigger) {
  if (!assistant.open) {
    lastAssistantTrigger = trigger;
    assistant.showModal();
    watchImpressions();
  }
  renderChat();
}

function cancelExplanation() {
  state.pending?.abort();
  state.pending = null;
  state.lastFailure = null;
  state.contextOffer = null;
  state.conversation = [];
}

function removeOffers(refs) {
  const decision = state.decision;
  const removed = decision.offers.filter(({ id }) => refs.includes(id));
  const nodes = new Set(removed.map(({ offerId }) => `offer:${offerId}`));
  decision.offers = decision.offers.filter(({ id }) => !refs.includes(id));
  if (decision.graph) {
    decision.graph = { ...decision.graph, edges: decision.graph.edges.map((edge) =>
      nodes.has(edge.to) ? { ...edge, accepted: false, reason_code: 'stale_offer' } : edge),
    };
  }
  state.conversation = state.conversation.filter((entry) =>
    !entry.sources?.some((offer) => refs.includes(offer.id))
  );
}

async function submit(intent, id, retry = false) {
  if (state.pending || state.busy) return;
  const decision = state.decision;
  const offer = offers().find((item) => item.id === id) ?? (intent === 'compare' ? offers()[0] : null);
  if (!decision || !offer) return;
  state.contextOffer = intent === 'why' ? offer.id : null;
  state.lastFailure = null;
  if (retry) state.conversation.pop();
  else state.conversation.push({ role: 'user', text: intent === 'compare'
    ? 'Сравните доступные предложения' : `Почему мне подходит «${offer.name}»?` });
  const pending = new AbortController();
  state.pending = pending;
  renderChat();
  try {
    const result = await backend.explain(offer.id, intent, decision.offers, pending.signal);
    if (state.pending !== pending || state.decision !== decision) return;
    if (result.status === 'changed' || result.status === 'unavailable') {
      removeOffers(result.removeRefs);
      state.notice = result.status === 'changed' ? 'Условия изменились. Прежнее предложение скрыто.'
        : 'Подтвердить условия не удалось. Затронутые предложения скрыты.';
      state.refresh = true;
      renderPage();
    } else if (result.status === 'forbidden') {
      removeOffers(decision.offers.map(({ id }) => id));
      state.notice = 'Подбор устарел для текущей сессии. Обновите рекомендации.';
      state.refresh = true;
      renderPage();
    } else if (result.status !== 'ok') {
      throw new Error('Unknown explanation status');
    }
    state.conversation.push(result);
  } catch {
    if (state.pending !== pending) return;
    state.lastFailure = { intent, id: offer.id };
    state.conversation.push({ text: 'Не удалось получить объяснение. Попробуйте ещё раз.' });
  } finally {
    if (state.pending === pending) {
      state.pending = null;
      renderChat();
    }
  }
}

async function update(work) {
  if (state.busy) return;
  state.busy = true;
  state.error = '';
  settingsSave.disabled = true;
  renderPage();
  if (assistant.open) renderChat();
  try {
    await work();
  } catch {
    state.error = 'Сервер не ответил. Повторите запрос.';
    if (settings.open) {
      settings.querySelector('.settings-error').textContent = state.error;
    }
  } finally {
    state.busy = false;
    settingsSave.disabled = false;
    renderPage();
    if (assistant.open) renderChat();
  }
}

async function loadRecommendations() {
  cancelExplanation();
  state.decision = null;
  let decision;
  try {
    decision = await backend.load();
  } catch (error) {
    if (error.status !== 401 || !state.profile) throw error;
    await backend.open(state.profile.id);
    decision = await backend.load();
  }
  state.profile = decision.profile;
  state.decision = decision;
  state.notice = '';
  state.refresh = false;
  reported = new Set();
}

async function selectProfile(id) {
  await backend.open(id);
  state.profile = null;
  await loadRecommendations();
}

async function initialize() {
  state.profiles = await backend.profiles();
  if (!state.profiles.length) throw new Error('No profiles returned');
  profileSelect.innerHTML = state.profiles.map((p) =>
    `<option value="${escape(p.id)}">${escape(p.name)}${p.name.includes(p.group) ? '' : ` · ${escape(p.group)}`}</option>`
  ).join('');
  await selectProfile(state.profiles[0].id);
}

function openSettings() {
  if (!state.profiles.length || state.busy) return;
  profileSelect.value = state.profile?.id ?? state.profiles[0].id;
  scenarioSelect.value = 'reset';
  settings.querySelector('.settings-error').textContent = '';
  settings.showModal();
  watchImpressions();
}

document.addEventListener('click', (event) => {
  const trigger = event.target.closest('[data-action]');
  if (!trigger) return;
  const { action, id } = trigger.dataset;
  switch (action) {
    case 'settings': openSettings(); break;
    case 'assistant': openAssistant(trigger); break;
    case 'why':
    case 'compare':
      openAssistant(trigger);
      submit(action, id);
      break;
    case 'offer': showOffer(id); break;
    case 'order': showOrder(id); break;
    case 'refresh': update(async () => {
      if (state.profile) await loadRecommendations();
      else await initialize();
      announcements.textContent = 'Рекомендации обновлены.';
    }); break;
    case 'retry-agent':
      if (state.lastFailure) submit(state.lastFailure.intent, state.lastFailure.id, true);
      break;
    case 'close': trigger.closest('dialog')?.close(); break;
  }
});

document.querySelector('#settings-form').addEventListener('submit', (event) => {
  event.preventDefault();
  update(async () => {
    settings.querySelector('.settings-error').textContent = '';
    const profileId = profileSelect.value;
    const action = scenarioSelect.value;
    if (profileId !== state.profile?.id || !state.decision) {
      await selectProfile(profileId);
    } else {
      cancelExplanation();
      await backend.snapshot('reset');
      await loadRecommendations();
    }
    if (action !== 'reset') {
      if (offers().length) {
        await backend.snapshot(action);
        state.notice = action === 'price_change'
          ? 'Цена первой карточки изменилась. Нажмите «Почему?», чтобы проверить условия.'
          : 'Источник недоступен. Нажмите «Почему?», чтобы проверить условия.';
      } else {
        state.notice = 'Для этого сценария выберите профиль с рекомендациями.';
      }
    }
    settings.close();
  });
});

document.querySelector('.catalog-search').addEventListener('submit', (event) => {
  event.preventDefault();
  const input = document.querySelector('#search-query');
  const term = input.value.trim();
  if (term) {
    const destination = `#search?${new URLSearchParams({ q: term })}`;
    if (location.hash === destination) main.focus();
    else location.hash = destination;
  }
});

for (const dialog of [assistant, settings, details]) dialog.addEventListener('close', watchImpressions);
assistant.addEventListener('close', () => {
  if (lastAssistantTrigger?.isConnected) lastAssistantTrigger.focus();
  else main.focus({ preventScroll: true });
});
window.addEventListener('hashchange', () => {
  if (location.hash === '#main') return;
  renderPage();
  window.scrollTo(0, 0);
  main.focus({ preventScroll: true });
});

document.querySelectorAll('[data-icon]').forEach((element) => { element.innerHTML = icon(element.dataset.icon); });
update(initialize);
