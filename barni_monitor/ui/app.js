"use strict";

const $ = id => document.getElementById(id);
const sourceNames = {};
const segmentNames = {
  all: "Все источники", market: "Розница РФ и Ситилинк", case_fixture: "Витрины кейса",
  reference: "Ситилинк · эталон", b2c_ru: "Розница РФ",
  crossborder_b2c: "Трансграничная розница", b2b_wholesale: "Опт",
  telegram_promo: "Telegram · промо", telegram_price_list: "Telegram · прайс-листы",
};
const categoryNames = {
  laptops: "Ноутбуки", phones: "Смартфоны", disks: "Накопители", mice: "Мыши", keyboards: "Клавиатуры",
};
const palette = ["#2350c8", "#097c57", "#d97706", "#7c3aed", "#be123c", "#0e7490"];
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

function tableRow(values, classes = {}, rowClass = "") {
  const row = element("tr", undefined, rowClass);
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

async function refreshReviewBadge() {
  try {
    const queue = await api("/api/review");
    const badge = $("review-badge");
    badge.textContent = String(queue.length);
    badge.hidden = !queue.length;
  } catch { /* non-blocking */ }
}

function switchTab(selected) {
  for (const item of document.querySelectorAll("nav button")) {
    $(item.dataset.view).hidden = selected !== item.dataset.view;
    if (item.dataset.view === selected) item.setAttribute("aria-current", "page");
    else item.removeAttribute("aria-current");
  }
  const active = document.querySelector(`nav button[data-view="${selected}"]`);
  $("page-title").textContent = selected === "market" ? "Мониторинг цен" : active.childNodes[0].textContent.trim();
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
  renderNormalizedSpecs(data.product, data.current);
  const segment = $("segment");
  const oldValue = segment.value;
  const groups = ["all", "market", ...new Set(data.history.map(offer => offer.segment))];
  segment.replaceChildren(...groups.map(group => new Option(segmentNames[group] || group, group)));
  if (groups.includes(oldValue)) segment.value = oldValue;
  renderCoverage();
  renderMarket();
}

function renderNormalizedSpecs(product, offers) {
  const pills = [
    categoryNames[product.category] || product.category,
    `Бренд: ${product.brand}`,
    `Модель: ${product.model}`,
  ];
  const merged = {};
  for (const offer of offers) {
    Object.assign(merged, offer.normalized_specs || {});
  }
  if (merged.memory_config) pills.push(`Память: ${merged.memory_config.toUpperCase()}`);
  else {
    if (merged.ram_gb) pills.push(`RAM: ${merged.ram_gb} ГБ`);
    if (merged.storage_gb) pills.push(`Накопитель: ${merged.storage_gb >= 1024 ? (merged.storage_gb / 1024) + " ТБ" : merged.storage_gb + " ГБ"}`);
  }
  if (merged.color) pills.push(`Цвет: ${merged.color}`);
  if (merged.dpi) pills.push(`Сенсор: ${merged.dpi} DPI`);
  if (merged.sim) pills.push(`SIM: ${merged.sim}`);
  $("normalized-specs").replaceChildren(...pills.map(text => element("span", text, "spec-pill")));
}

function renderCoverage() {
  const sources = productData.sources;
  const counts = sources.filter(item => item.status === "found").length;
  const latest = sources.reduce((mostRecent, source) => {
    const observed = Date.parse(source.last_checked);
    return observed > mostRecent ? observed : mostRecent;
  }, 0);
  $("market-freshness").textContent = latest ? "Последняя проверка · " + localDate(latest) : "";
  const extra = sources.filter(item => item.registry === "additional").length;
  const demo = sources.filter(item => item.segment === "case_fixture" && item.status === "found").length;
  $("offer-coverage").textContent = `Охват цен · внешние магазины: ${counts - demo} · витрины кейса: ${demo}`;
  $("source-count").textContent = " · " + counts + " с ценами / " + sources.length +
    (extra ? " · " + (sources.length - extra) + " по кейсу + " + extra + " доп." : "");
  $("source-coverage").replaceChildren(table(["Источник", "Тип данных", "Результат", "Проверка"], sources.map(row => {
    const stateBadge = element("span", sourceStates[row.status] || row.status,
      row.status === "found" ? "badge badge-ok" :
      row.status === "review" ? "badge badge-warn" :
      row.status === "blocked" || row.status === "unavailable" ? "badge badge-bad" : "badge badge-muted");
    return tableRow([sourceLink(row.label, row.url), segmentNames[row.segment], stateBadge, localDate(row.last_checked)]);
  })));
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

function stockBadge(row) {
  return element("span", offerStock(row),
    row.in_stock === true ? "badge badge-ok" : row.in_stock === false ? "badge badge-bad" : "badge badge-muted");
}

function offerSource(row, isBest, bestLabel = "Лучшая цена") {
  const box = element("div");
  box.append(sourceLink(storeName(row.source), row.url));
  if (isBest) box.append(element("span", bestLabel, "badge badge-best"));
  if (row.attributes?.sim_variant) box.append(element("div", row.attributes.sim_variant, "bar-meta"));
  return box;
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
  const largest = Math.max(own ?? 0, ...rows.map(row => row.rub_minor ?? row.price_minor));
  const chart = element("ol", undefined, "price-bars");
  const visible = own == null ? rows : [{source: null, price_minor: own, rub_minor: own, in_stock: true}, ...rows];
  for (const offer of visible) {
    const valueMinor = offer.rub_minor ?? offer.price_minor;
    const item = element("li");
    const label = offer.source ? storeName(offer.source) : "Наша цена";
    const line = element("div", undefined, "bar-label");
    line.append(element("span", label), element("strong", money(valueMinor)));
    const track = element("div", undefined, "bar-track");
    const fill = element("div", undefined, "bar-fill " +
      (offer.source == null ? "bar-own" :
       offer.in_stock === false ? "bar-unavailable" :
       offer.segment === "case_fixture" ? "bar-fixture" : "bar-shop"));
    fill.style.width = Math.max(4, Math.round(100 * valueMinor / largest)) + "%";
    track.append(fill);
    item.append(line, track);
    if (offer.source != null) {
      const meta = element("div", undefined, "bar-meta");
      const stockLabel = offer.segment === "case_fixture" && offer.in_stock == null ? "Учебная витрина" : offerStock(offer);
      meta.append(element("span", stockLabel), comparePrice(valueMinor, own));
      item.append(meta);
    }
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
    stockBadge(row),
    formatAttributes(row),
  ], {2: "money"}));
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
  const chartOffers = offers.filter(row => row.rub_minor != null);
  const inStockComparable = offers.filter(row => comparable(row) && (row.in_stock === true || row.segment === "case_fixture"));
  const prices = inStockComparable.map(row => row.price_minor);
  const lowest = prices.length ? Math.min(...prices) : null;
  const bestOffer = lowest == null ? null : inStockComparable.find(row => row.price_minor === lowest);
  const highest = prices.length ? Math.max(...prices) : null;
  const promos = offers.filter(row => row.discount_pct > 0 || row.promo);

  $("metrics").replaceChildren(...[
    ["Наша цена", money(own), own == null ? "Задайте цену выше для сравнения" : "Сохранена для SKU #" + productData.product.sku],
    [chosen === "case_fixture" || fixtureFallback ? "Минимум в учебных данных" : "Минимум рынка (в наличии)", money(lowest),
     bestOffer ? `Площадка: ${storeName(bestOffer.source)}` : "Нет подтверждённого наличия"],
    ["Разница к нашей цене", comparePrice(lowest, own),
     highest && lowest && highest > lowest ? `Разброс: ${money(lowest)} — ${money(highest)}` : "По актуальному срезу"],
    ["Акции и охват", `${promos.length} / ${offers.length}`, "С промо-условиями из текущих предложений"],
  ].map(([label, value, sub]) => {
    const card = element("div", undefined, "metric");
    const headline = element("strong");
    headline.append(value instanceof Node ? value : String(value));
    card.append(element("p", label), headline, element("span", sub, "metric-sub"));
    return card;
  }));

  renderPromos(promos);
  renderPriceBars(chartOffers, own, chosen === "case_fixture" || fixtureFallback);
  const orderedSegments = ["b2c_ru", "reference", "crossborder_b2c", "telegram_promo", "telegram_price_list", "b2b_wholesale", "case_fixture"];
  offers.sort((a, b) => orderedSegments.indexOf(a.segment) - orderedSegments.indexOf(b.segment) ||
     (a.rub_minor ?? Infinity) - (b.rub_minor ?? Infinity));
  $("offers").replaceChildren(...offers.map(row => {
    const isBest = bestOffer && row.source === bestOffer.source && row.external_id === bestOffer.external_id;
    const minAll = offers.some(item => item.rub_minor != null && item.rub_minor < (lowest ?? Infinity));
    const bestBadge = minAll ? "Мин. в рознице" : "Лучшая цена";
    return tableRow([
      offerSource(row, isBest, bestBadge), segmentNames[row.segment] || row.segment,
      money(row.price_minor, row.currency), money(row.old_price_minor, row.currency),
      row.discount_pct == null ? "—" : row.discount_pct.toLocaleString("ru") + "%",
      comparePrice(row.rub_minor, own),
      stockBadge(row),
      row.promo || "—", localDate(row.observed_at),
    ], {2: "money"}, isBest ? "row-best" : "");
  }));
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
  const width = 660, height = 250, left = 84, right = 24, top = 18, bottom = 36;
  const times = points.map(item => Date.parse(item.observed_at));
  const prices = points.map(item => item.rub_minor);
  const minTime = Math.min(...times), maxTime = Math.max(...times);
  const padding = Math.max((Math.max(...prices) - Math.min(...prices)) * .14, Math.min(...prices) * .01);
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
    svg.append(svgNode("line", {x1: left, x2: width - right, y1: pos, y2: pos, stroke: "#e2e6ee", "stroke-dasharray": tick ? "4 3" : "none"}),
               svgNode("text", {x: left - 10, y: pos + 4, "text-anchor": "end", fill: "#334155", "font-size": 12, "font-weight": 600}, money(Math.round(price / 100) * 100)));
  }
  for (const timestamp of new Set([minTime, maxTime])) {
    const label = new Intl.DateTimeFormat("ru", {dateStyle: "short", timeStyle: "short"}).format(timestamp);
    const anchor = minTime === maxTime ? "middle" : timestamp === minTime ? "start" : "end";
    svg.append(svgNode("text", {x: x(timestamp), y: height - 12, "text-anchor": anchor, fill: "#334155", "font-size": 12, "font-weight": 600}, label));
  }
  const groups = new Map();
  for (const point of points) {
    const id = point.source + "|" + point.external_id;
    if (!groups.has(id)) groups.set(id, []);
    groups.get(id).push(point);
  }
  const legend = element("div", undefined, "legend");
  const tooltip = element("p", "Наведите на точку, чтобы увидеть цену, площадку и время наблюдения.", "chart-tooltip");
  [...groups.values()].forEach((group, index) => {
    const color = palette[index % palette.length];
    const coords = group.map(point => [x(Date.parse(point.observed_at)), y(point.rub_minor)]);
    if (coords.length > 1) {
      const area = `${coords[0][0]},${height - bottom} ` + coords.map(pair => pair.join(",")).join(" ") + ` ${coords[coords.length - 1][0]},${height - bottom}`;
      svg.append(svgNode("polygon", {points: area, fill: color, opacity: "0.07"}));
      svg.append(svgNode("polyline", {
        points: coords.map(pair => pair.join(",")).join(" "),
        fill: "none", stroke: color, "stroke-width": 2.6, "stroke-linecap": "round", "stroke-linejoin": "round",
        "stroke-dasharray": group[0].segment === "case_fixture" ? "5 4" : "none",
      }));
    }
    coords.forEach(([cx, cy], idx) => {
      const tip = storeName(group[idx].source) + " · " + money(group[idx].rub_minor) + " · " + localDate(group[idx].observed_at);
      const dot = svgNode("circle", {cx, cy, r: 4.5, fill: color, stroke: "#fff", "stroke-width": 1.8, tabindex: 0, "aria-label": tip});
      dot.append(svgNode("title", {}, tip));
      for (const event of ["pointerenter", "focus"]) dot.addEventListener(event, () => { tooltip.textContent = tip; });
      svg.append(dot);
    });
    const key = element("span", undefined, "legend-key");
    const marker = svgNode("svg", {viewBox: "0 0 12 12", "aria-hidden": "true"});
    marker.append(svgNode("circle", {cx: 6, cy: 6, r: 4, fill: color}));
    key.append(marker, storeName(group[0].source) + (group[0].segment === "case_fixture" ? " · витрина" : ""));
    legend.append(key);
  });
  container.append(svg, legend, tooltip);
}

async function overview() {
  const rows = await api("/api/summary");
  const section = $("overview-content");
  const withPrices = rows.filter(r => r.min_price_minor != null).length;
  const totalSources = rows.reduce((acc, r) => acc + r.sources_count, 0);
  const totalReview = rows.reduce((acc, r) => acc + r.review_count, 0);
  const stats = element("div", undefined, "overview-stats");
  for (const [label, val, sub] of [
    ["Товаров в каталоге", String(rows.length), "Эталонный набор Ситилинка"],
    ["SKU с ценами", `${withPrices} / ${rows.length}`, "Покрытие тестового набора"],
    ["Всего связок «SKU × площадка»", String(totalSources), "Подтверждённые предложения"],
    ["Ожидают проверки", String(totalReview), "Спорные конфигурации / цвета"],
  ]) {
    const card = element("div", undefined, "metric");
    card.append(element("p", label), element("strong", val), element("span", sub, "metric-sub"));
    stats.append(card);
  }
  const tableRows = rows.map(row => {
    const tr = tableRow([
      `#${row.sku}`,
      element("span", categoryNames[row.category] || row.category, "badge badge-muted"),
      `${row.brand} ${row.model}`,
      String(row.sources_count),
      money(row.min_price_minor),
      row.best_source ? storeName(row.best_source) : "—",
      money(row.max_price_minor),
      money(row.own_price_minor),
      comparePrice(row.min_price_minor, row.own_price_minor),
      row.review_count ? element("span", String(row.review_count), "badge badge-warn") : element("span", "0", "badge badge-ok"),
    ], {4: "money", 6: "money", 7: "money"}, "row-clickable");
    tr.title = "Открыть товар в разделе «Рынок»";
    tr.addEventListener("click", safe(async () => {
      $("product").value = String(row.sku);
      switchTab("market");
      await selectProduct();
    }));
    return tr;
  });
  section.replaceChildren(
    element("h2", "Сводная матрица по всем 14 эталонам"),
    element("p", "Нажмите на любую строку, чтобы открыть детальную аналитику по товару.", "panel-sub"),
    stats,
    table(["SKU", "Категория", "Модель", "Площадок", "Мин. цена", "Лучший магазин", "Макс. цена", "Наша цена", "К нашей цене", "Проверка"], tableRows),
  );
}

async function audit() {
  const data = await api("/api/audit");
  const section = $("audit-content");
  section.replaceChildren(
    element("h2", "Последние запуски по источникам"),
    table(["Старт", "Источник", "Статус", "Карточки", "Ошибки"], data.sources.map(row => tableRow([
      localDate(row.started_at), storeName(row.source),
      element("span", row.status, row.status === "ok" ? "badge badge-ok" : row.status === "failed" ? "badge badge-bad" : "badge badge-muted"),
      row.offers, row.errors,
    ]))),
    element("h2", "Ошибки сбора"),
    table(["Время", "Источник", "Код", "Подробности"], data.errors.map(row => tableRow([
      localDate(row.observed_at), storeName(row.source), element("span", row.code, "badge badge-bad"), row.detail,
    ]))),
  );
  if (data.pending_delivery) section.prepend(element("p", "Ожидают доставки в Kafka: " + data.pending_delivery));
}

async function review() {
  const [data, history] = await Promise.all([api("/api/review"), api("/api/review/history")]);
  await refreshReviewBadge();
  const section = $("review-content");
  const skuLabel = sku => [...$("product").options].find(option => option.value === String(sku))?.textContent || sku;
  const makeActions = (row, choices) => {
    const actions = element("div", undefined, "action-group");
    for (const [decision, label, cls] of choices) {
      const button = element("button", label, cls);
      button.type = "button";
      button.addEventListener("click", async () => {
        for (const control of actions.children) control.disabled = true;
        try {
          await api("/api/review", {
            method: "POST", headers: {"Content-Type": "application/json"},
            body: JSON.stringify({source: row.source, external_id: row.external_id, sku: row.candidate_sku ?? row.sku, decision}),
          });
          await review();
        } catch (error) {
          updateStatus(error.message);
          for (const control of actions.children) control.disabled = false;
        }
      });
      actions.append(button);
    }
    return actions;
  };
  const blocks = [
    element("h2", "Очередь проверки матчей"),
    element("p", "Спорные сопоставления, ожидающие решения оператора.", "panel-sub"),
  ];
  if (!data.length) {
    blocks.push(element("p", "Новых спорных карточек в очереди нет — все текущие совпадения рассмотрены.", "empty"));
  } else {
    blocks.push(table(["Источник", "Карточка", "Кандидат", "Причина", "Уверенность", "Решение"], data.map(row =>
      tableRow([
        sourceLink(storeName(row.source), row.url), row.name, skuLabel(row.sku),
        row.match_method || "—", row.confidence,
        makeActions(row, [["accepted", "Подтвердить", "btn-accept"], ["rejected", "Отклонить", "btn-reject"]]),
      ])
    )));
  }
  blocks.push(
    element("h2", "Принятые и отклонённые решения"),
    element("p", "Ранее рассмотренные карточки — решение можно изменить или вернуть карточку обратно в очередь.", "panel-sub"),
  );
  if (!history.length) {
    blocks.push(element("p", "История модерации пока пуста.", "empty"));
  } else {
    blocks.push(table(["Источник", "Карточка", "Кандидат", "Статус", "Дата решения", "Изменить"], history.map(row => {
      const badge = element("span", row.decision === "accepted" ? "Подтверждено" : "Отклонено",
        row.decision === "accepted" ? "badge badge-ok" : "badge badge-bad");
      const choices = [
        ...(row.decision !== "accepted" ? [["accepted", "Подтвердить", "btn-accept"]] : []),
        ...(row.decision !== "rejected" ? [["rejected", "Отклонить", "btn-reject"]] : []),
        ["reset", "В очередь", ""],
      ];
      return tableRow([
        sourceLink(storeName(row.source), row.url), row.name, skuLabel(row.candidate_sku ?? row.sku),
        badge, localDate(row.reviewed_at), makeActions(row, choices),
      ]);
    })));
  }
  section.replaceChildren(...blocks);
}

function safe(callback) {
  return async (...args) => {
    updateStatus();
    try { await callback(...args); } catch (error) { updateStatus(error.message); }
  };
}

document.querySelectorAll("nav button").forEach(button => button.addEventListener("click", safe(async () => {
  const selected = button.dataset.view;
  switchTab(selected);
  await {market: selectProduct, overview, audit, review}[selected]();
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
    await refreshReviewBadge();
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
  $("product").replaceChildren(...catalog.map(item => new Option(`#${item.sku} · ${item.brand} ${item.model}`, item.sku)));
  const requested = new URLSearchParams(location.search).get("sku");
  if (catalog.some(item => String(item.sku) === requested)) $("product").value = requested;
  await Promise.all([selectProduct(), refreshReviewBadge()]);
})();
