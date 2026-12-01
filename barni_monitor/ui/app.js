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
  no_price: "Цена в карточке не подтверждена",
  variant_unverified: "Конфигурация карточки не подтверждена",
  no_candidate: "Ссылка на точную карточку не найдена", no_offer: "Цена в собранных данных не подтверждена",
  not_checked: "Ожидает проверки",
};
let productData, requestIndex = 0, supersetOrigin = "", displayedPriceSku, savingPrice = false;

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
  $("own-price").disabled = true;
  $("own-price-save").disabled = true;
  const data = await api("/api/product/" + $("product").value);
  if (marker !== requestIndex) return;
  const previous = productData?.own_price?.price_minor ?? null;
  const keepDraft = displayedPriceSku === data.product.sku && priceDraft().minor !== previous;
  productData = data;
  if (!keepDraft) {
    const saved = data.own_price?.price_minor;
    $("own-price").value = saved == null ? "" : (saved / 100).toLocaleString("ru", {maximumFractionDigits: 2});
  }
  displayedPriceSku = data.product.sku;
  updateOwnPrice();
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
  const latest = sources.reduce((mostRecent, source) => {
    const observed = Date.parse(source.last_checked);
    return observed > mostRecent ? observed : mostRecent;
  }, 0);
  $("market-freshness").textContent = latest ? "Последняя проверка товара · " + localDate(latest) : "";
  const extra = sources.filter(item => item.registry === "additional").length;
  const demo = sources.filter(item => item.segment === "case_fixture" && item.status === "found").length;
  $("offer-coverage").textContent = `Собраны цены · внешние источники: ${counts - demo} · учебные витрины: ${demo}`;
  $("source-count").textContent = " · " + counts + " с ценами / " + sources.length +
    (extra ? " · " + (sources.length - extra) + " по кейсу + " + extra + " доп." : "");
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
}

function priceDraft() {
  const raw = $("own-price").value.replace(/\s/g, "");
  const match = raw.match(/^([0-9]{1,12})(?:[.,]([0-9]{1,2}))?$/);
  const minor = match ? Number(match[1]) * 100 + Number((match[2] || "").padEnd(2, "0")) : 0;
  const valid = !raw || minor > 0;
  return {raw, valid, minor: valid && raw ? minor : null};
}

function updateOwnPrice() {
  const draft = priceDraft();
  const saved = productData.own_price?.price_minor ?? null;
  const dirty = draft.minor !== saved;
  $("own-price").disabled = savingPrice;
  $("own-price-save").disabled = savingPrice || !draft.valid || !dirty;
  $("own-price-save").textContent = !draft.raw && saved != null ? "Убрать цену" : "Сохранить";
  $("price-note").textContent = savingPrice ? "Сохраняем цену…" :
    !draft.valid ? "Введите цену больше нуля с точностью до двух знаков после запятой." :
    dirty ? "Черновик. Сравнение обновлено, сохраните цену для этого товара." :
    saved != null ? "Сохранено · " + localDate(productData.own_price.updated_at) :
    "Введите цену, чтобы увидеть сравнение. Цена сохраняется отдельно для каждого товара.";
}

function comparePrice(other, own) {
  if (own == null || other == null) return element("span", "—");
  const delta = other - own;
  if (!delta) return element("span", "Та же цена", "gap-flat");
  const percent = (100 * Math.abs(delta) / own).toLocaleString("ru", {maximumFractionDigits: 1});
  const rank = delta < 0 ? "дешевле" : "дороже";
  return element("span", money(Math.abs(delta)) + " " + rank + " · " + percent + "%",
    delta < 0 ? "gap-lower" : "gap-higher");
}

function offerStock(row) {
  return row.in_stock === true ? "В наличии" : row.in_stock === false ? "Нет в наличии" : "Наличие не указано";
}

function offerSource(row) {
  const label = sourceLink(storeName(row.source), row.url);
  if (!row.attributes?.sim_variant) return label;
  const detail = element("div");
  detail.append(label, element("div", row.attributes.sim_variant, "bar-stock"));
  return detail;
}

function renderPriceBars(offers, own, demo) {
  const root = $("price-bars");
  const cheapest = new Map();
  const rank = stock => stock === true ? 0 : stock === null ? 1 : 2;
  for (const offer of offers) {
    const stored = cheapest.get(offer.source);
    if (!stored || rank(offer.in_stock) < rank(stored.in_stock) ||
        (rank(offer.in_stock) === rank(stored.in_stock) && offer.price_minor < stored.price_minor)) {
      cheapest.set(offer.source, offer);
    }
  }
  const rows = [...cheapest.values()].sort((a, b) => a.price_minor - b.price_minor);
  if (!rows.length) {
    root.replaceChildren(element("p", demo ? "Нет цен учебных витрин для этого товара." :
      "Пока нет сопоставимых цен российских магазинов в выбранном сегменте.", "empty"));
    return;
  }
  const largest = Math.max(own ?? 0, ...rows.map(row => row.price_minor));
  const chart = element("ol", undefined, "price-bars");
  const visible = own == null ? rows : [{source: null, price_minor: own, in_stock: true}, ...rows];
  for (const offer of visible) {
    const item = element("li");
    const label = offer.source ? storeName(offer.source) : "Наша цена";
    const line = element("div", undefined, "bar-label");
    line.append(element("span", label), element("strong", money(offer.price_minor)));
    const bar = element("meter");
    bar.min = 0;
    bar.max = largest;
    bar.value = offer.price_minor;
    bar.setAttribute("aria-label", label);
    bar.className = offer.source == null ? "bar-own" : offer.in_stock === false ? "bar-unavailable" : "bar-shop";
    item.append(line, bar);
    if (offer.source != null) item.append(element("span", offerStock(offer), "bar-stock"));
    chart.append(item);
  }
  root.replaceChildren(chart);
}

function promoTypes(row) {
  const types = [];
  if (row.discount_pct > 0) types.push("Скидка " + row.discount_pct.toLocaleString("ru") + "%");
  for (const [pattern, name] of [
    [/промокод|купон/i, "Промокод"], [/trade[ -]?in|трейд/i, "Trade-in"],
    [/подар|бесплатно/i, "Подарок"], [/бонус|кешб|кэшб/i, "Бонусы"],
    [/рассроч/i, "Рассрочка"], [/специальная цена|спеццен/i, "Спеццена"],
  ]) {
    if (pattern.test(row.promo || "")) types.push(name);
  }
  return types.length ? types : ["Промо"];
}

function renderPromos(offers) {
  const suffix = new Intl.PluralRules("ru").select(offers.length);
  $("promo-count").textContent = offers.length ?
    offers.length + " " + ({one: "предложение", few: "предложения"}[suffix] || "предложений") : "";
  const cards = offers.map(row => {
    const card = element("article", undefined, "promo-card");
    const heading = element("h3");
    heading.append(sourceLink(storeName(row.source), row.url));
    const tags = element("div", undefined, "promo-tags");
    tags.append(...promoTypes(row).map(label => element("span", label, "promo-tag")));
    const price = element("div", undefined, "promo-price");
    price.append(element("strong", money(row.price_minor, row.currency)));
    if (row.old_price_minor > row.price_minor) {
      price.append(element("del", money(row.old_price_minor, row.currency)),
        element("span", "Экономия " + money(row.old_price_minor - row.price_minor, row.currency), "promo-saving"));
    }
    card.append(element("p", segmentNames[row.segment] || row.segment, "promo-segment"), heading, tags, price);
    if (row.promo) card.append(element("p", row.promo, "promo-conditions"));
    card.append(element("p", offerStock(row) + " · Проверено " + localDate(row.observed_at), "promo-meta"));
    return card;
  });
  $("promo-cards").replaceChildren(...cards);
  if (!cards.length) $("promo-cards").append(element("p", "В выбранном сегменте пока нет подтверждённых акций.", "empty"));
}

function formatAttributes(row) {
  const attrs = row.attributes || {};
  const entries = Object.entries(attrs)
    .filter(([, val]) => val !== null && val !== undefined && val !== "" && !(Array.isArray(val) && !val.length))
    .map(([key, val]) => {
      if (key === "additionalProperty" && Array.isArray(val)) {
        return val.map(p => (p && p.name && p.value != null ? `${p.name}: ${p.value}` : "")).filter(Boolean).join("; ");
      }
      if (typeof val === "object") return `${key}: ${JSON.stringify(val)}`;
      return `${key}: ${val}`;
    })
    .filter(Boolean);
  if (row.description) entries.push(`Описание: ${row.description}`);
  return entries.length ? entries.join(" · ") : "Нет дополнительных характеристик";
}

function renderSpecsHistory(history) {
  const root = $("specs-history");
  if (!root) return;
  if (!history.length) {
    $("specs-count").textContent = "";
    root.replaceChildren(element("p", "Наблюдений с характеристиками пока нет.", "empty"));
    return;
  }
  const ordered = [...history].sort((a, b) => Date.parse(b.observed_at) - Date.parse(a.observed_at));
  $("specs-count").textContent = `${ordered.length} зап.`;
  const rows = ordered.slice(0, 30).map(row => tableRow([
    sourceLink(storeName(row.source), row.url),
    localDate(row.observed_at),
    money(row.price_minor, row.currency),
    offerStock(row),
    formatAttributes(row),
  ]));
  root.replaceChildren(table(["Источник", "Наблюдение", "Цена", "Наличие", "Характеристики и описание"], rows));
}

function renderMarket() {
  const chosen = $("segment").value;
  const isRetail = row => ["b2c_ru", "reference"].includes(row.segment);
  const included = row => chosen === "all" || (chosen === "market" ? isRetail(row) : row.segment === chosen);
  const offers = productData.current.filter(included);
  const history = productData.history.filter(included);
  const own = priceDraft().minor;
  const hasRetailRub = offers.some(row => isRetail(row) && row.currency === "RUB");
  const fixtureFallback = chosen === "all" && !hasRetailRub;
  const comparable = row => (isRetail(row) || chosen === "case_fixture" || (fixtureFallback && row.segment === "case_fixture")) && row.currency === "RUB";
  const prices = offers.filter(row => comparable(row) && (row.in_stock === true || row.segment === "case_fixture"))
    .map(row => row.price_minor);
  const lowest = prices.length ? Math.min(...prices) : null;
  const promos = offers.filter(row => row.discount_pct > 0 || row.promo);
  $("metrics").replaceChildren(...[
    ["Наша цена", money(own)],
    [chosen === "case_fixture" || fixtureFallback ? "Минимум в учебных данных" : "Минимум среди товаров в наличии", money(lowest)],
    ["Минимум к нашей цене", comparePrice(lowest, own)],
    ["Предложений с акциями", promos.length],
  ].map(([label, value]) => {
    const card = element("div", undefined, "metric");
    const headline = element("strong");
    headline.append(value instanceof Node ? value : String(value));
    card.append(element("p", label), headline);
    return card;
  }));
  renderPromos(promos);
  renderPriceBars(offers.filter(comparable), own, chosen === "case_fixture" || fixtureFallback);
  const orderedSegments = ["b2c_ru", "reference", "crossborder_b2c", "telegram_promo", "telegram_price_list", "b2b_wholesale", "case_fixture"];
  offers.sort((a, b) => orderedSegments.indexOf(a.segment) - orderedSegments.indexOf(b.segment) ||
     (a.rub_minor ?? Infinity) - (b.rub_minor ?? Infinity));
  $("offers").replaceChildren(...offers.map(row => tableRow([
    offerSource(row), segmentNames[row.segment] || row.segment,
    money(row.price_minor, row.currency), money(row.old_price_minor, row.currency),
    row.discount_pct == null ? "—" : row.discount_pct.toLocaleString("ru") + "%",
    comparePrice(comparable(row) ? row.price_minor : null, own),
    offerStock(row),
    row.promo || "—", localDate(row.observed_at),
  ], {2: "money"})));
  if (!offers.length) {
    const row = tableRow(["Наблюдений для этого товара пока нет."]);
    row.firstChild.colSpan = 9;
    $("offers").append(row);
  }
  renderSpecsHistory(history);
  const window = $("history-range").value;
  const threshold = window === "all" ? 0 : Date.now() - Number(window) * 86400000;
  const points = history.filter(row => row.rub_minor != null && Date.parse(row.observed_at) >= threshold);
  $("history-note").textContent = points.length + " наблюд. · ₽";
  renderChart(points);
  if (supersetOrigin) renderSuperset(chosen);
}

function renderChart(points) {
  const container = $("chart");
  container.replaceChildren();
  if (!points.length) {
    container.append(element("p", "За этот период наблюдений пока нет.", "empty"));
    return;
  }
  const width = 640, height = 240, left = 83, right = 23, top = 18, bottom = 35;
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
  const svg = svgNode("svg", {viewBox: `0 0 ${width} ${height}`, role: "img", "aria-label": "История наблюдений цены по площадкам"});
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
    if (coords.length > 1) svg.append(svgNode("polyline", {points: coords.map(pair => pair.join(",")).join(" "),
      fill: "none", stroke: color, "stroke-width": 2.5, "stroke-linecap": "round", "stroke-linejoin": "round",
      "stroke-dasharray": group[0].segment === "case_fixture" ? "5 4" : "none"}));
    coords.forEach(([cx, cy], index) => {
      const tip = storeName(group[index].source) + " · " + money(group[index].rub_minor) + " · " + localDate(group[index].observed_at);
      const dot = svgNode("circle", {cx, cy, r: 4.5, fill: color, stroke: "#fff", "stroke-width": 1.5, tabindex: 0, "aria-label": tip});
      dot.append(svgNode("title", {}, tip));
      for (const event of ["pointerenter", "focus"]) dot.addEventListener(event, () => { tooltip.textContent = tip; });
      svg.append(dot);
    });
    const key = element("span", undefined, "legend-key");
    const marker = svgNode("svg", {viewBox: "0 0 12 12", "aria-hidden": "true"});
    marker.append(svgNode("circle", {cx: 6, cy: 6, r: 4, fill: color}));
    key.append(marker, storeName(group[0].source) + (group[0].segment === "case_fixture" ? " · учебная витрина" : ""));
    legend.append(key);
  });
  const tooltip = element("p", "Наведите на точку, чтобы увидеть цену и время.", "chart-tooltip");
  container.append(svg, legend, tooltip);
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
$("history-range").addEventListener("change", renderMarket);
$("own-price").addEventListener("input", () => {
  updateOwnPrice();
  renderMarket();
});
$("own-price-form").addEventListener("submit", async event => {
  event.preventDefault();
  if (!productData || $("own-price-save").disabled) return;
  const sku = productData.product.sku;
  const draft = priceDraft();
  savingPrice = true;
  updateOwnPrice();
  let error;
  try {
    const data = await api("/api/own-price/" + sku, {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({price: draft.raw || null}),
    });
    if (productData.product.sku === sku) productData.own_price = data.own_price;
  } catch (failure) {
    error = failure.message;
  } finally {
    savingPrice = false;
    if (String(productData.product.sku) === $("product").value) {
      updateOwnPrice();
      if (error && productData.product.sku === sku) $("price-note").textContent = error;
    }
  }
});
$("bi-refresh").addEventListener("click", () => {
  const frame = $("bi-frame");
  frame.src = frame.src;
});
$("collect").addEventListener("click", safe(async () => {
  $("collect").disabled = true;
  const sku = $("product").value;
  const run = globalThis.crypto?.randomUUID?.() || `market-${Date.now()}-${Math.random().toString(36).slice(2)}`;
  const total = productData.sources.length;
  let running = true;
  let polling = false;
  updateStatus("Проверяем витрины, магазины и каналы для выбранного товара…");
  const poll = setInterval(async () => {
    if (polling) return;
    polling = true;
    try {
      const state = await api("/api/run/" + run);
      if (running && $("product").value === sku) {
        updateStatus(`Обработано источников: ${state.completed} из ${state.total ?? total}…`);
      }
    } catch { /* The full collection response reports errors. */ }
    finally { polling = false; }
  }, 1400);
  try {
    const result = await api(`/api/collect?sku=${sku}&run_id=${run}`, {method: "POST"});
    if ($("product").value !== sku) return;
    await selectProduct();
    const message = {ok: "Наблюдения обновлены.", partial: "Сбор частично успешен. Подробности в журнале.",
      failed: "Сбор завершился с ошибками. Подробности в журнале."}[result.status] || "Запуск зарегистрирован.";
    updateStatus(message + (result.delivery === "pending" ? " События ожидают отправки в Kafka." : ""));
  } finally {
    running = false;
    clearInterval(poll);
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
