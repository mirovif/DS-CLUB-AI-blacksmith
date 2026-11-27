"use strict";

const byId = (id) => document.getElementById(id);
const profileSelect = byId("profile-select");
const offerList = byId("offer-list");
const snapshotButtons = Array.from(document.querySelectorAll("[data-action]"));
const refreshOffers = byId("refresh-offers");
const explanation = byId("explanation");
const state = { decision: null, updating: false, explanationRequest: 0, explanationRefs: [] };

const relations = {
  dependent_addon: "Совместимое дополнение",
  compatibility: "Совместимое дополнение",
  compatible_addon: "Совместимое дополнение",
  independent_addon: "Дополняет покупку",
  standalone_addon: "Дополняет покупку",
  complement: "Дополняет покупку",
  upgrade: "Обновление редакции",
  renewal: "Продление",
};
const reasons = {
  missing_offer: "Оффер отсутствует в каталоге",
  offer_not_found: "Оффер отсутствует в каталоге",
  unconfirmed_match: "Соответствие оффера не подтверждено",
  ambiguous_match: "Не удалось однозначно определить оффер",
  ambiguous_offer: "Не удалось однозначно определить оффер",
  already_purchased: "Товар уже есть в истории покупок",
  already_bought: "Товар уже есть в истории покупок",
  possible_already_bought: "Возможно, товар уже куплен",
  unavailable: "Товар недоступен",
  unknown_availability: "Доступность товара не подтверждена",
  invalid_price: "Цена не подтверждена",
  unconfirmed_price: "Цена не подтверждена",
  unknown_applicability: "Применимость для этого клиента не подтверждена",
  wrong_organization_type: "Предложение для другого типа клиента",
  wrong_client_type: "Предложение для другого типа клиента",
  unknown_client_type: "Тип клиента не подтверждён",
  unknown_organization_type: "Тип организации не подтверждён",
  missing_evidence: "Связь с покупкой не подтверждена",
  unverified_relation: "Связь с покупкой не подтверждена",
  missing_offer_snapshot: "Условия не подтверждены снимком каталога",
  stale_snapshot: "Снимок каталога устарел",
  unknown_compatibility: "Совместимость не подтверждена",
  incompatible: "Товар несовместим с покупкой",
  incompatible_release: "Версия покупки не подходит",
  incompatible_platform: "Платформа не подходит",
  duplicate_item: "Товар уже представлен в подборе",
  stale_offer: "Условия изменились или недоступны",
};

function element(tag, css = "", value = "") {
  const result = document.createElement(tag);
  result.className = css;
  result.textContent = value;
  return result;
}

function linkToSource(value) {
  if (typeof value !== "string" || !value.trim()) return null;
  try {
    const url = new URL(value, document.baseURI);
    if (url.protocol !== "https:" && url.protocol !== "http:") return null;
    const link = element("a", "", "Источник ↗");
    link.href = url.href;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.dataset.testid = "edge-source";
    return link;
  } catch {
    return null;
  }
}

function currencyText(amount, currency) {
  return new Intl.NumberFormat("ru-RU", {
    style: "currency", currency, minimumFractionDigits: 0, maximumFractionDigits: 2,
  }).format(Number(amount));
}

function costText(cost) {
  if (!cost || cost.amount == null) return "Неизвестна";
  const amount = Number(cost.amount);
  if (!Number.isFinite(amount)) return "Неизвестна";
  const value = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 10 }).format(amount);
  return cost.currency ? `${value} ${cost.currency}` : value;
}

function usageText(calls) {
  if (!Array.isArray(calls)) return "Неизвестно";
  if (calls.length === 0) return "0";
  const complete = calls.every((call) => call && [call.prompt_tokens, call.completion_tokens]
    .every((count) => Number.isInteger(count) && count >= 0));
  if (!complete) return "Данные неполные";
  const totals = calls.reduce((sum, call) => ({
    input: sum.input + call.prompt_tokens, output: sum.output + call.completion_tokens,
  }), { input: 0, output: 0 });
  return `${totals.input.toLocaleString("ru-RU")} на входе · ${totals.output.toLocaleString("ru-RU")} на выходе`;
}

function dateText(value) {
  if (!value) return "Дата не указана";
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return "Дата не указана";
  return new Intl.DateTimeFormat("ru-RU", {
    dateStyle: "medium", timeStyle: "short", timeZone: "Europe/Moscow",
  }).format(date);
}

function notice(id, message = "") {
  const target = byId(id);
  target.textContent = message;
  target.hidden = !message;
}

async function request(path, { body, explanationResponse = false } = {}) {
  const options = body ? {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  } : {};
  const response = await fetch(path, options);
  const result = await response.json();
  const isExplanationStatus = explanationResponse && ["changed", "unavailable", "forbidden"].includes(result.status);
  if (!response.ok && !isExplanationStatus) throw new Error(`HTTP ${response.status}`);
  return result;
}

function updateControls() {
  profileSelect.disabled = state.updating || !profileSelect.value;
  for (const button of snapshotButtons) button.disabled = state.updating || !state.decision;
  refreshOffers.disabled = state.updating;
}

async function updateScreen(work, failureMessage) {
  if (state.updating) return;
  state.updating = true;
  updateControls();
  notice("api-error");
  try {
    await work();
  } catch {
    notice("api-error", failureMessage);
  } finally {
    state.updating = false;
    updateControls();
  }
}

function cardButton(label, css, card, intent) {
  const button = element("button", css, label);
  button.type = "button";
  button.addEventListener("click", () => explain(card, intent));
  return button;
}

function makeCard(card) {
  const article = element("article", "offer-card");
  article.dataset.testid = "offer-card";
  article.dataset.offerRef = card.offer_ref;
  const badges = element("div", "card-labels");
  badges.append(element("span", "relation-label", relations[card.relation_type] || "Связь с покупкой"));
  if (!card.item_id) badges.append(element("span", "catalog-label", "Из каталога"));
  const price = element("p", "card-price", currencyText(card.amount, card.currency));
  price.dataset.testid = "offer-price";
  const actions = element("div", "card-actions");
  actions.append(
    cardButton("Почему?", "button primary", card, "why"),
    cardButton("Сравнить", "button", card, "compare"),
  );
  article.append(badges, element("h3", "", card.name), price, element("p", "offer-cause", card.fact), actions);
  return article;
}

function renderOffers(cards) {
  offerList.replaceChildren(...cards.map(makeCard));
  const count = byId("offer-count");
  count.textContent = String(cards.length);
  count.hidden = cards.length === 0;
  byId("empty-offers").hidden = cards.length > 0;
}

function renderPurchases(profile) {
  const purchases = profile.purchases || [];
  byId("purchases-profile").textContent = profile.name || "";
  const group = byId("profile-group");
  group.textContent = profile.group || "";
  group.hidden = !profile.group;
  const items = purchases.map((purchase) => {
    const item = element("li", "purchase");
    item.dataset.testid = "purchase-item";
    const marker = element("span", "purchase-icon", "▣");
    marker.setAttribute("aria-hidden", "true");
    const copy = element("span");
    copy.append(element("strong", "", purchase.name || purchase.item_id));
    const attributes = [purchase.release, purchase.platform].filter(Boolean);
    if (attributes.length) copy.append(element("small", "", attributes.join(" · ")));
    item.append(marker, copy);
    return item;
  });
  byId("purchase-list").replaceChildren(...items);
  byId("empty-purchases").hidden = items.length > 0;
}

function renderGraph(graph, rejected) {
  const labels = new Map(graph.nodes.map((node) => [node.id, node.label]));
  const edges = graph.edges.map((edge) => {
    const item = element("li", edge.accepted ? "edge" : "edge rejected");
    const route = element("div", "edge-route");
    route.append(
      element("span", "", labels.get(edge.from) || edge.from),
      element("span", "edge-arrow", "→"),
      element("span", "", labels.get(edge.to) || edge.to),
    );
    const description = edge.accepted
      ? relations[edge.label] || edge.label || "Связь с покупкой"
      : reasons[edge.reason_code || edge.label] || "Не показано";
    const meta = element("div", "edge-meta");
    meta.append(element("span", "", description));
    const source = linkToSource(edge.source_url);
    if (source) meta.append(source);
    item.append(route, meta);
    return item;
  });
  byId("edge-list").replaceChildren(...edges);
  byId("empty-graph").hidden = edges.length > 0;
  const exclusions = rejected.map((rejection) => {
    const item = element("li", "rejection");
    item.dataset.testid = "rejection";
    item.append(
      element("strong", "", rejection.name || rejection.offer_id),
      document.createTextNode(` · ${reasons[rejection.reason_code] || "Не прошло проверку"}`),
    );
    return item;
  });
  byId("rejection-list").replaceChildren(...exclusions);
}

function dismissExplanation() {
  state.explanationRequest++;
  state.explanationRefs = [];
  explanation.hidden = true;
}

async function loadRecommendations() {
  state.decision = null;
  dismissExplanation();
  byId("offer-notice").hidden = true;
  byId("supporting").hidden = true;
  byId("offer-count").hidden = true;
  byId("profile-group").hidden = true;
  byId("empty-offers").hidden = true;
  byId("loading").hidden = false;
  offerList.replaceChildren();
  try {
    const decision = await request("/api/recommendations");
    decision.cards = decision.cards.slice(0, 3);
    renderPurchases(decision.profile);
    renderOffers(decision.cards);
    renderGraph(decision.graph, decision.rejected);
    byId("supporting").hidden = false;
    state.decision = decision;
    if (decision.cards.length) {
      request("/api/impressions", {
        body: { decision_id: decision.decision_id, offer_refs: decision.cards.map((card) => card.offer_ref) },
      }).catch(() => {});
    }
  } finally {
    byId("loading").hidden = true;
  }
}

function removeStaleOffers(result, remove, focusRefresh) {
  const decision = state.decision;
  const affected = decision.cards.filter((card) => remove.has(card.offer_ref));
  if (!affected.length) return;
  const affectedNodes = new Set(affected.flatMap((card) => [card.offer_id, `offer:${card.offer_id}`]));
  decision.cards = decision.cards.filter((card) => !remove.has(card.offer_ref));
  decision.graph.edges = decision.graph.edges.map((edge) => affectedNodes.has(edge.to)
    ? { ...edge, accepted: false, reason_code: "stale_offer" }
    : edge);
  decision.rejected.push(...affected.map((card) => ({ ...card, reason_code: "stale_offer" })));
  renderOffers(decision.cards);
  renderGraph(decision.graph, decision.rejected);
  byId("offer-notice-text").textContent = result.status === "changed"
    ? "Условия изменились. Старая карточка скрыта."
    : "Подтвердить условия не удалось. Карточка скрыта.";
  byId("offer-notice").hidden = false;
  if (focusRefresh) refreshOffers.focus();
}

async function explain(card, intent) {
  if (state.updating || !state.decision) return;
  const decision = state.decision;
  const ticket = ++state.explanationRequest;
  state.explanationRefs = intent === "compare" ? decision.cards.map((item) => item.offer_ref) : [card.offer_ref];
  byId("explanation-heading").textContent = intent === "compare" ? "Сравнение предложений" : "Почему это предложение?";
  byId("explanation-text").textContent = "Проверяем условия и факты…";
  byId("explanation-meta").hidden = true;
  explanation.hidden = false;
  try {
    const result = await request("/explanations", {
      body: { offer_ref: card.offer_ref, intent }, explanationResponse: true,
    });
    if (decision !== state.decision) return;
    if (result.status === "changed" || result.status === "unavailable") {
      const remove = new Set(result.remove_offer_refs || []);
      remove.add(result.remove_offer_ref || card.offer_ref);
      const affectsExplanation = state.explanationRefs.some((ref) => remove.has(ref));
      if (affectsExplanation) dismissExplanation();
      removeStaleOffers(result, remove, affectsExplanation);
      return;
    }
    if (ticket !== state.explanationRequest) return;
    if (result.status !== "ok") {
      byId("explanation-text").textContent = "Эта карточка недоступна в текущей сессии. Обновите подбор.";
      return;
    }
    byId("explanation-text").textContent = result.text;
    byId("explanation-date").textContent = dateText(result.checked_at);
    byId("explanation-cost").textContent = costText(result.cost);
    byId("explanation-usage").textContent = usageText(result.usage);
    byId("explanation-latency").textContent = result.latency_ms == null ? "Не измерена" : `${result.latency_ms} мс`;
    byId("explanation-mode").textContent = result.fallback ? "Серверный шаблон" : "Ответ с моделью";
    byId("explanation-meta").hidden = false;
    explanation.scrollIntoView({ block: "nearest" });
  } catch {
    if (ticket === state.explanationRequest) {
      byId("explanation-text").textContent = "Не удалось получить объяснение. Повторите запрос позже.";
    }
  }
}

async function changeProfile() {
  dismissExplanation();
  const currentProfile = state.decision?.profile.id;
  try {
    await request("/api/session", { body: { profile_id: profileSelect.value } });
  } catch (error) {
    if (currentProfile) profileSelect.value = currentProfile;
    throw error;
  }
  notice("snapshot-notice");
  await loadRecommendations();
}

const recommendationError = "Не удалось обновить рекомендации. Повторите запрос или выберите демо-профиль.";

profileSelect.addEventListener("change", () => updateScreen(changeProfile, recommendationError));
refreshOffers.addEventListener("click", () => updateScreen(loadRecommendations, recommendationError));
byId("close-explanation").addEventListener("click", dismissExplanation);

for (const button of snapshotButtons) {
  button.addEventListener("click", () => updateScreen(async () => {
    const action = button.dataset.action;
    await request("/api/demo/snapshot", { body: { action } });
    dismissExplanation();
    if (action === "reset") {
      notice("snapshot-notice");
      await loadRecommendations();
      return;
    }
    notice("snapshot-notice", action === "price_change"
      ? "Цена изменена в учебном каталоге. Откройте «Почему?», чтобы проверить карточку."
      : "Учебный источник недоступен. Откройте «Почему?», чтобы проверить карточку.");
  }, "Не удалось переключить сценарий. Повторите попытку."));
}

const navLinks = Array.from(document.querySelectorAll(".navigation a"));
for (const link of navLinks) {
  link.addEventListener("click", () => {
    for (const item of navLinks) item.removeAttribute("aria-current");
    link.setAttribute("aria-current", "location");
  });
}

updateScreen(async () => {
  const result = await request("/api/profiles");
  const options = result.profiles.map((profile) => {
    const label = profile.name.includes(profile.group) ? profile.name : `${profile.name} · ${profile.group}`;
    const option = element("option", "", label);
    option.value = profile.id;
    option.dataset.group = profile.group;
    return option;
  });
  profileSelect.replaceChildren(...options);
  if (!options.length) throw new Error("No demo profiles");
  await changeProfile();
}, "Не удалось открыть демо. Проверьте, что локальный сервер запущен, и обновите страницу.").finally(() => {
  byId("loading").hidden = true;
});
