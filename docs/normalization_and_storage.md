# Нормализация данных и архитектура хранения (MerlionTech)

Документ описывает правила приведения собранных данных к единому формату и устройство хранилища истории цен, скидок, промо-условий, наличия и характеристик.

---

## 1. Нормализация данных в коде (`barni_monitor/domain.py`)

Каждая карточка, полученная из HTML-витрины, внешнего интернет-магазина (JSON-LD / Microdata / Open Graph / CSS / Playwright) или публичного Telegram-канала, проходит единую функцию `normalize(raw, catalog)` до попадания в БД и брокер сообщений.

### 1.1. Валидация обязательных полей
Запись отклоняется (`ValueError` → счётчик ошибок и топик `prices.dlq` с кодом `ERR_INVALID_RECORD`), если:
- отсутствует непустое название товара `name` или идентификатор карточки на площадке `external_id`;
- валюта `currency` не соответствует трёхбуквенному коду ISO-4217 (`[A-Z]{3}`);
- цена не является конечным положительным числом в допустимом диапазоне `(0; 10^12)` или меньше 1 минимальной денежной единицы;
- `old_price` меньше текущей цены `price`;
- `in_stock` имеет тип, отличный от `bool` или `None`;
- время наблюдения `observed_at` не является корректной ISO-8601 датой.

### 1.2. Денежные значения и скидки (`amount`, `normalize`)
- **Отсутствие float-погрешностей:** входные строки вида `"62 990 ₽"`, `"12 999,75 руб."`, `"$1,299.50"`, `"11\xa0599 ₽"` очищаются от пробелов, неразрывных пробелов и символов валют (`₽`, `руб.`, `RUB`, `$`, `USD`, `¥`, `CNY`, `€`, `EUR`), после чего парсятся через `decimal.Decimal` с округлением `ROUND_HALF_UP`.
- **Минимальные единицы (копейки/центы):** текущая цена хранится как целое `price_minor` (`BIGINT`), цена до скидки — `old_price_minor`. Например, `62 990 ₽` → `6299000`.
- **Размер скидки (`discount_pct`):** при наличии `old_price_minor > price_minor` рассчитывается `round(100 * (old - price) / old, 2)`.
- **Рублёвый эквивалент (`rub_minor`):**
  - для `currency == "RUB"` курс равен `1`, `rub_minor = price_minor`;
  - для иностранной валюты применяется явный курс `fx.rate` с сохранением ссылки на источник курса `fx_reference`; если курс не передан, `rub_minor = None` (исключается из рублёвых графиков).

### 1.3. Время, наличие и сегменты
- **Время (`utc_timestamp`):** любое время приводится к UTC ISO-8601 с точностью до миллисекунд (`YYYY-MM-DDTHH:MM:SS.mmm+00:00`).
- **Наличие (`in_stock`):** строго трёхзначное состояние: `true` (в наличии), `false` (нет в наличии), `null` (площадка не сообщает наличие — значение не додумывается).
- **Сегмент (`segment`):** источник классифицируется по типу рынка:
  - `case_fixture` — учебные витрины кейса;
  - `reference` — эталон (Ситилинк);
  - `b2c_ru` — российская розница;
  - `crossborder_b2c` — трансграничная розница;
  - `b2b_wholesale` — опт;
  - `telegram_promo`, `telegram_price_list` — публичные Telegram-каналы.

### 1.4. Нормализация наименований и спецификаций (`normalized`, `extract_normalized_specs`)
Помимо исходных `attributes` и `description`, для каждой записи вычисляется объект `normalized_specs`:
- `normalized_name` — нормализованное наименование (Unicode NFKC, `casefold`, `ё → е`, унифицированные единицы памяти и разделители);
- `brand` — канонический бренд с учётом алиасов (`Bloody` → `A4TECH`);
- `memory_config` — пара «RAM/SSD» в едином формате (`12/256 gb`);
- `ram_gb`, `storage_gb` — объёмы памяти в гигабайтах (`1 ТБ` → `1024`, `5 ТБ` → `5120`);
- `color` — каноническое название цвета (`чёрный`, `графит`, `бургунди`, `серебристый`, `серый`, `синий`, `зелёный` из русских и английских формулировок);
- `dpi`, `cpu`, `sim` — ключевые технические характеристики категории.

### 1.5. Детерминированный ключ идемпотентности (`event_id`)
Для каждого наблюдения вычисляется `event_id = SHA-256(source, external_id, run_id)` (либо `event_run_id` для постов Telegram). Повторный запуск с тем же `--run-id` не создаёт дубликатов ни в PostgreSQL (`ON CONFLICT DO NOTHING`), ни в ClickHouse (`ReplacingMergeTree`).

---

## 2. Хранилище данных и история изменений

Система использует **двухконтурное хранение**:
1. **Оперативное хранилище — PostgreSQL 16** ([store.py](../barni_monitor/store.py)): источник правды для веб-интерфейса, расписания, журнала запусков, очереди ручной проверки, собственных цен и транзакционного Outbox.
2. **Аналитическое хранилище — ClickHouse** ([01-schema.sql](../storage/01-schema.sql)): витрина потоковых событий из Kafka для BI-дашборда Apache Superset.

### 2.1. ER-диаграмма оперативной базы (PostgreSQL)

```mermaid
erDiagram
  RUNS ||--o{ SOURCE_RUNS : "run_id"
  RUNS ||--o{ ERRORS : "run_id"
  RUNS ||--o{ HISTORY : "run_id"
  HISTORY }o--o| REVIEW : "source + external_id"
  OUTBOX }o--|| HISTORY : "event_key = event_id"
  OWN_PRICES {
    int sku PK
    bigint price_minor
    text updated_at
  }
  RUNS {
    text id PK
    text started_at
    text finished_at
    text status
    int requested_sku
    text sources
  }
  SOURCE_RUNS {
    bigserial seq
    text run_id PK
    text source PK
    text status
    int offers
    int errors
  }
  ERRORS {
    bigserial seq
    text id PK
    text run_id FK
    text source
    text code
    text detail
    text url
    text observed_at
  }
  HISTORY {
    text event_id PK
    text run_id FK
    int sku
    text source
    text external_id
    text observed_at
    text status
    text document
  }
  REVIEW {
    text source PK
    text external_id PK
    int sku
    text decision
    text reviewed_at
  }
  OUTBOX {
    bigserial seq
    text topic PK
    text event_key PK
    text document
    text queued_at
    text delivered_at
  }
  PRICE_STATE {
    text source PK
    text external_id PK
    int sku PK
    text currency PK
    text observed_at
    bigint price
  }
  SENT_ALERTS {
    text id PK
  }
```

### 2.2. Таблицы и представления PostgreSQL
- `runs` — реестр запусков сбора (ручных, по расписанию и CLI) с набором источников и итоговым статусом (`running`, `ok`, `partial`, `failed`).
- `source_runs` — результат проверки каждого источника в рамках запуска (`offers`, `errors`, `status`: `ok`, `partial`, `failed`, `no_offer`, `no_candidate`, `skipped`).
- `errors` — типизированные ошибки сбора (`ERR_SOURCE_UNAVAILABLE`, `ERR_ROBOTS`, `ERR_ANTIBOT_BLOCKED`, `ERR_DATA_NOT_FOUND`, `ERR_VARIANT_UNVERIFIED`, `ERR_INVALID_RECORD`, `ERR_SOURCE_CONFIG`).
- `history` — **полная история всех наблюдений** (индексы `history_sku_at` и `history_offer_at`). В `document` хранится полный нормализованный JSON-документ (цена, старая цена, скидка, наличие, промо, атрибуты, `normalized_specs`, URL, метод извлечения, уверенность).
- `review` — решения оператора по спорным карточкам (`accepted` / `rejected`). Решение не переписывает историю, а применяется поверх неё при чтении (`LEFT JOIN review`).
- `own_prices` — сохранённая розничная цена MerlionTech для каждого SKU (`CHECK (price_minor > 0)`).
- `outbox` — транзакционная исходящая очередь в Kafka (`prices.raw`, `prices.enriched`, `prices.dlq`, `prices.runs`); фоновый воркер каждые 60 секунд досылает недоставленные события.
- `price_state`, `sent_alerts` — состояние для детектора падения цены более чем на 5% в Spark (`stream.py`) и дедупликации уведомлений Telegram (`telegram.py`).
- **SQL-представления `v_price_history` и `v_current_offers`:** автоматически создаются в PostgreSQL и отдают плоскую типизированную таблицу с колонками `sku`, `source`, `price`, `old_price`, `price_rub`, `discount_pct`, `in_stock`, `promo`, `attributes`, `normalized_specs`, `observed_at` — к ней можно подключаться напрямую любым SQL-клиентом.

### 2.3. Формирование актуального среза (`latest_and_history`)
1. Выбираются все записи из `history`, у которых `status = 'auto'` (и нет отклонения в `review`) либо оператор подтвердил совпадение (`review.decision = 'accepted'`), отсортированные по `(observed_at, event_id)`.
2. Полный список формирует массив `history` (для графиков динамики и истории изменения характеристик).
3. Последнее наблюдение для каждой пары `(source, external_id)` попадает в актуальный срез `current`.
4. Для сегментов Telegram дополнительно применяется фильтр свежести (`observed_at >= NOW() - INTERVAL '14 days'`), чтобы устаревшие посты не искажали текущую цену рынка.

### 2.4. Потоковый контур (Kafka → Spark → ClickHouse)
1. При сборе события атомарно пишутся в PostgreSQL (`history` + `outbox`), после чего `flush_outbox()` отправляет их в Kafka (`prices.raw`, `prices.dlq`, `prices.runs`).
2. **Spark Structured Streaming** ([stream.py](../barni_monitor/stream.py)) читает `prices.raw`, применяет ту же функцию `normalize()`, отправляет валидные записи в `prices.enriched`, битые — в `prices.dlq`, а при падении цены > 5% для товара в наличии — в `alerts.price_drop`.
3. **ClickHouse** через таблицы `Engine = Kafka` (`enriched_ingress`, `dlq_ingress`, `run_ingress`) и материализованные представления загружает события в:
   - `barni.price_history` (`ReplacingMergeTree ORDER BY event_id`) — вся история для витрины `bi_history`;
   - `barni.current_states` (`AggregatingMergeTree` с `argMaxState`) — актуальное состояние по каждой паре `(sku, source, external_id)` для витрины `bi_current`.
4. **Apache Superset** строит интерактивные BI-дашборды поверх `barni.bi_current` и `barni.bi_history`.
