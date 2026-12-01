"use strict";

const $ = id => document.getElementById(id);
const sourceNames = {};
const segmentNames = {
  all: "Все источники", market: "Розница РФ и Ситилинк", case_fixture: "Витрины кейса", reference: "Ситилинк · эталон", b2c_ru: "Розница РФ",
  crossborder_b2c: "Трансграничная розница", b2b_wholesale: "Опт",
  telegram_promo: "Telegram · промо", telegram_price_list: "Telegram · прайс-листы",
};
const palette = ["#315cc4", "#078459", "#ac5608", "#9841a3", "#9e3b50", "#2d788f"];
const sourceStates = {
  found: "Есть цена", review: "Проверка конфигурации", different_category: "Другая категория витрины",
  blocked: "Доступ ограничен", unavailable: "Сбор не удался",
  no_candidate: "Нет ссылки на карточку", no_offer: "Подтверждённое предложение не найдено",
  not_checked: "Ожидает проверки",
};
let productData, requestIndex = 0, supersetOrigin = "";

function element(tag, value, className) {
  const node = document.createElement(tag);
  if (value !== undefined) node.textContent = value;
  if (className) node.className = className;
  return node;
}

async function api(url, options) {
  const response = await fetch(url, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Запрос не выполнен");
  return data;
}

function money(minor, currency = "RUB") {
  return minor == null ? "—" : new Intl.NumberFormat("ru", {
    style: "currency", currency, maximumFractionDigits: minor % 100 ? 2 : 0,
  }).format(minor / 100);
}

function localDate(value) {
  return value ? new Date(value).toLocaleString("ru-RU") : "—";
}

function storeName(source) {
  return sourceNames[source] || source;
}

function sourceLink(name, url) {
  if (!url || !url.startsWith("https://")) return name;
  const link = element("a", name);
  link.href = url;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  return link;
}

function tableRow(values, classes = {}) {
  const row = element("tr");
  for (const [index, value] of values.entries()) {
    const cell = element("td", undefined, classes[index]);
    if (value instanceof Node) cell.append(value);
    else cell.textContent = value;
    row.append(cell);
  }
  return row;
}

function table(headers, rows) {
  const container = element("div", undefined, "scroll");
  const content = element("table");
  const head = element("thead");
  const header = element("tr");
  headers.forEach(value => header.append(element("th", value)));
  head.append(header);
  const body = element("tbody");
  body.append(...rows);
  content.append(head, body);
  container.append(content);
  return container;
}

function updateStatus(message = "") {
  $("status").textContent = message;
}

async function selectProduct() {
  const marker = ++requestIndex;
  const data = await api("/api/product/" + $("product").value);
  if (marker !== requestIndex) return;
  productData = data;
  $("product-name").textContent = data.product.name;
  const segment = $("segment");
  const oldValue = segment.value;
  const groups = ["all", "market", ...new Set(data.history.map(offer => offer.segment))];
  segment.replaceChildren(...groups.map(group => new Option(segmentNames[group] || group, group)));
  if (groups.includes(oldValue)) segment.value = oldValue;
  renderCoverage();
  renderMarket();
}

function renderCoverage() {
  const sources = productData.sources;
  const counts = sources.filter(item => item.status === "found").length;
  $("source-count").textContent = " · " + counts + " с ценами / " + sources.length;
  $("source-coverage").replaceChildren(table(["Источник", "Тип данных", "Результат", "Проверка"], sources.map(row => tableRow([
    sourceLink(row.label, row.url), segmentNames[row.segment], sourceStates[row.status], localDate(row.last_checked),
  ]))));
}

function filterMask(id, column, values) {
  const filter = values.length ? `filters:!((col:${column},op:IN,val:!(${values.join(",")})))` : "";
  return `${id}:(id:${id},extraFormData:(${filter}),filterState:(value:!(${values.join(",")})))`;
}

function renderSuperset(chosen) {
  if (!supersetOrigin) return;
  const base = new URL("/superset/dashboard/merliontech-cp2/", supersetOrigin);
  const segments = chosen === "all" ? [] : chosen === "market" ? ["b2c_ru", "reference"] : [chosen];
  const filters = [filterMask("NATIVE_FILTER-sku", "sku", [productData.product.sku]),
                   filterMask("NATIVE_FILTER-segment", "segment", segments)];
  base.searchParams.set("native_filters", "(" + filters.join(",") + ")");
  $("bi-link").href = base.href;
  base.searchParams.set("standalone", "2");
  base.searchParams.set("show_filters", "0");
  if ($("bi-frame").src !== base.href) $("bi-frame").src = base.href;
  $("bi-panel").hidden = false;
  $("local-chart").hidden = true;
}

function renderMarket() {
  const chosen = $("segment").value;
  const isRetail = row => ["b2c_ru", "reference"].includes(row.segment);
  const included = row => chosen === "all" || (chosen === "market" ? isRetail(row) : row.segment === chosen);
  const offers = productData.current.filter(included);
  const history = productData.history.filter(included);
  const prices = offers.filter(row => (chosen !== "all" || isRetail(row)) && row.in_stock !== false)
    .map(row => row.rub_minor).filter(value => value != null);
  const live = new Set(productData.current.filter(row => row.segment !== "case_fixture").map(row => row.source));
  const discounts = offers.filter(row => row.discount_pct > 0 || row.promo).length;
  $("metrics").replaceChildren(...[
    ["Внешних источников с ценой", `${live.size} / ${productData.sources.filter(row => row.segment !== "case_fixture").length}`],
    [chosen === "all" ? "Минимум в рознице РФ" : "Минимальная цена в рублях", money(prices.length ? Math.min(...prices) : null)],
    ["Скидки и промо в таблице", discounts],
  ].map(([label, value]) => {
    const card = element("div", undefined, "metric");
    card.append(element("p", label), element("strong", value));
    return card;
  }));
  const orderedSegments = ["b2c_ru", "reference", "crossborder_b2c", "telegram_promo", "telegram_price_list", "b2b_wholesale", "case_fixture"];
  offers.sort((a, b) => orderedSegments.indexOf(a.segment) - orderedSegments.indexOf(b.segment) ||
     (a.rub_minor ?? Infinity) - (b.rub_minor ?? Infinity));
  $("offers").replaceChildren(...offers.map(row => tableRow([
    sourceLink(storeName(row.source), row.url), segmentNames[row.segment] || row.segment,
    money(row.price_minor, row.currency), money(row.old_price_minor, row.currency),
    row.discount_pct == null ? "—" : row.discount_pct.toLocaleString("ru") + "%",
    row.in_stock === true ? "В наличии" : row.in_stock === false ? "Нет в наличии" : "Нет данных",
    row.promo || "—", localDate(row.observed_at),
  ], {2: "money"})));
  if (!offers.length) {
    const row = tableRow(["Наблюдений для этого товара пока нет."]);
    row.firstChild.colSpan = 8;
    $("offers").append(row);
  }
  const total = history.filter(row => row.rub_minor != null).length;
  $("history-note").textContent = total + " набл. · ₽" + (chosen === "case_fixture" ? " · учебные витрины" : "");
  if (supersetOrigin) renderSuperset(chosen);
  else renderChart(history.filter(row => row.rub_minor != null));
}

function renderChart(points) {
  const container = $("chart");
  container.replaceChildren();
  if (!points.length) {
    container.append(element("p", "Цены для графика появятся после сбора.", "empty"));
    return;
  }
  const width = 900, height = 220, left = 95, right = 26, top = 14, bottom = 40;
  const times = points.map(item => Date.parse(item.observed_at));
  const prices = points.map(item => item.rub_minor);
  const minTime = Math.min(...times), maxTime = Math.max(...times);
  const padding = Math.max((Math.max(...prices) - Math.min(...prices)) * .12, Math.min(...prices) * .007);
  const min = Math.min(...prices) - padding, max = Math.max(...prices) + padding;
  const x = time => minTime === maxTime ? (width + left - right) / 2 :
    left + (time - minTime) * (width - left - right) / (maxTime - minTime);
  const y = price => top + (max - price) * (height - top - bottom) / (max - min);
  const svgNode = (tag, attrs, value) => {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    Object.entries(attrs).forEach(([key, attr]) => node.setAttribute(key, attr));
    if (value !== undefined) node.textContent = value;
    return node;
  };
  const svg = svgNode("svg", {viewBox: "0 0 900 220", role: "img", "aria-label": "История наблюдений цены по площадкам"});
  for (let tick = 0; tick <= 4; tick++) {
    const price = min + tick * (max - min) / 4;
    const pos = y(price);
    svg.append(svgNode("line", {x1: left, x2: width - right, y1: pos, y2: pos, stroke: "#dce3ee"}),
               svgNode("text", {x: left - 10, y: pos + 4, "text-anchor": "end", fill: "#53617b", "font-size": 13}, money(Math.round(price / 100) * 100)));
  }
  for (const timestamp of new Set([minTime, maxTime])) {
    const label = new Intl.DateTimeFormat("ru", {dateStyle: "short", timeStyle: "short"}).format(timestamp);
    const anchor = minTime === maxTime ? "middle" : timestamp === minTime ? "start" : "end";
    svg.append(svgNode("text", {x: x(timestamp), y: height - 14, "text-anchor": anchor, fill: "#53617b", "font-size": 13}, label));
  }
  const groups = new Map();
  for (const point of points) {
    const id = point.source + "|" + point.external_id;
    if (!groups.has(id)) groups.set(id, []);
    groups.get(id).push(point);
  }
  const legend = element("div", undefined, "legend");
  [...groups.values()].forEach((group, index) => {
    const color = palette[index % palette.length];
    const coords = group.map(point => [x(Date.parse(point.observed_at)), y(point.rub_minor)]);
    if (coords.length > 1) svg.append(svgNode("polyline", {points: coords.map(pair => pair.join(",")).join(" "), fill: "none", stroke: color, "stroke-width": 2.5}));
    coords.forEach(([cx, cy], index) => {
      const dot = svgNode("circle", {cx, cy, r: 4, fill: color});
      dot.append(svgNode("title", {}, storeName(group[index].source) + " · " + money(group[index].rub_minor) + " · " + localDate(group[index].observed_at)));
      svg.append(dot);
    });
    const key = element("span", undefined, "legend-key");
    const marker = svgNode("svg", {viewBox: "0 0 12 12", "aria-hidden": "true"});
    marker.append(svgNode("circle", {cx: 6, cy: 6, r: 4, fill: color}));
    key.append(marker, storeName(group[0].source));
    legend.append(key);
  });
  container.append(svg, legend);
}

async function audit() {
  const data = await api("/api/audit");
  const section = $("audit-content");
  section.replaceChildren(element("h2", "Последние запуски по источникам"),
    table(["Старт", "Источник", "Статус", "Карточки", "Ошибки"], data.sources.map(row => tableRow([
      localDate(row.started_at), storeName(row.source), row.status, row.offers, row.errors,
    ]))), element("h2", "Ошибки сбора"),
    table(["Время", "Источник", "Код", "Подробности"], data.errors.map(row => tableRow([
      localDate(row.observed_at), storeName(row.source), row.code, row.detail,
    ]))));
  if (data.pending_delivery) section.prepend(element("p", "Ожидают доставки в Kafka: " + data.pending_delivery));
}

async function review() {
  const data = await api("/api/review");
  const section = $("review-content");
  if (!data.length) {
    section.replaceChildren(element("p", "Очередь проверки пуста.", "empty"));
    return;
  }
  section.replaceChildren(table(["Источник", "Карточка", "Кандидат", "Уверенность", "Решение"], data.map(row => {
    const actions = element("div");
    for (const [decision, label] of [["accepted", "Подтвердить"], ["rejected", "Отклонить"]]) {
      const button = element("button", label);
      button.type = "button";
      button.addEventListener("click", async () => {
        for (const control of actions.children) control.disabled = true;
        try {
          await api("/api/review", {method: "POST", headers: {"Content-Type": "application/json"},
            body: JSON.stringify({source: row.source, external_id: row.external_id, sku: row.sku, decision})});
          await review();
        } catch (error) {
          updateStatus(error.message);
          for (const control of actions.children) control.disabled = false;
        }
      });
      actions.append(button);
    }
    const label = [...$("product").options].find(option => option.value === String(row.sku))?.textContent;
    return tableRow([storeName(row.source), row.name, label || row.sku, row.confidence, actions]);
  })));
}

function safe(callback) {
  return async (...args) => {
    updateStatus();
    try { await callback(...args); } catch (error) { updateStatus(error.message); }
  };
}

document.querySelectorAll("nav button").forEach(button => button.addEventListener("click", safe(async () => {
  const selected = button.dataset.view;
  for (const item of document.querySelectorAll("nav button")) {
    $(item.dataset.view).hidden = selected !== item.dataset.view;
    if (item === button) item.setAttribute("aria-current", "page");
    else item.removeAttribute("aria-current");
  }
  $("page-title").textContent = selected === "market" ? "Мониторинг цен" : button.textContent;
  await {market: selectProduct, audit, review}[selected]();
})));

$("product").addEventListener("change", safe(selectProduct));
$("segment").addEventListener("change", renderMarket);
$("bi-refresh").addEventListener("click", () => {
  const frame = $("bi-frame");
  frame.src = frame.src;
});
$("collect").addEventListener("click", safe(async () => {
  $("collect").disabled = true;
  const sku = $("product").value;
  updateStatus("Проверяем витрины, магазины и каналы для выбранного товара…");
  try {
    const result = await api("/api/collect?sku=" + sku, {method: "POST"});
    if ($("product").value !== sku) return;
    await selectProduct();
    const message = {ok: "Наблюдения обновлены.", partial: "Сбор частично успешен. Подробности в журнале.",
      failed: "Сбор завершился с ошибками. Подробности в журнале."}[result.status] || "Запуск зарегистрирован.";
    updateStatus(message + (result.delivery === "pending" ? " События ожидают отправки в Kafka." : ""));
  } finally {
    $("collect").disabled = false;
  }
}));

safe(async () => {
  const [catalog, sources] = await Promise.all([api("/api/catalog"), api("/api/sources")]);
  Object.assign(sourceNames, sources.fixtures);
  Object.entries(sources.web).forEach(([id, parts]) => sourceNames[id] = parts[0]);
  Object.keys(sources.telegram).forEach(id => sourceNames["telegram_" + id] = "@" + id);
  supersetOrigin = sources.superset_origin;
  $("product").replaceChildren(...catalog.map(item => new Option(item.brand + " " + item.model, item.sku)));
  const requested = new URLSearchParams(location.search).get("sku");
  if (catalog.some(item => String(item.sku) === requested)) $("product").value = requested;
  await selectProduct();
})();
