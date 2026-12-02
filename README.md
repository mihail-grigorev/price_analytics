# MerlionTech · Мониторинг цен конкурентов (команда «Барни»)

Автономный сервис для регулярного сбора цен, скидок, промо-акций, наличия и характеристик товаров конкурентов, сопоставления с 14 эталонами каталога Ситилинка, хранения истории в PostgreSQL / ClickHouse и визуализации на веб-дашборде и в Apache Superset.

---

## Документация проекта

- [Сопоставление товаров тестового набора (алгоритм и разбор по 14 SKU)](docs/matching.md)
- [Нормализация данных и архитектура хранения (PostgreSQL + Kafka + Spark + ClickHouse)](docs/normalization_and_storage.md)
- [Чекпоинт 2, архитектура v2 и процесс TO-BE](docs/checkpoint-2.md)
- [Матрица сопоставления по 5 учебным витринам (70 пар)](docs/matching.csv)
- [Полная матрица сопоставления по всем источникам (46 записей, 14/14 SKU)](docs/matching_full.csv)

---

## Архитектура и стек

- **Хранилище сайта и аудит:** **PostgreSQL 16** (`runs`, `source_runs`, `errors`, `history`, `review`, `outbox`, `own_prices`, `price_state`, `sent_alerts` + аналитические SQL-вьюхи `v_current_offers` и `v_price_history`).
- **API, планировщик и встроенный дашборд:** Python 3.12+, **FastAPI**, **Uvicorn**, **APScheduler**, **psycopg 3**.
- **Сбор данных:** каскад из парсеров 5 учебных HTML-витрин + публичных интернет-магазинов (`httpx`, `tenacity`, JSON-LD / Microdata / Open Graph / CSS-селекторы / **Playwright** / резервное извлечение через Ollama) + публичные Telegram-каналы.
- **Потоковая обработка и BI:** **Apache Kafka (KRaft)** → **Apache Spark Structured Streaming** → **ClickHouse** (`ReplacingMergeTree`, `AggregatingMergeTree`, `bi_current`, `bi_history`) → **Apache Superset 4.1.2**.

---

## Быстрый запуск (Docker Compose — рекомендуемый способ)

Требуются **Docker Desktop / Docker Engine** и свободные локальные порты `18080`, `18088`, `18123`, `18432`. Для чистого запуска клонируйте репозиторий. Если он уже скачан, выполните команды из его корня.

```powershell
git clone https://github.com/mihail-grigorev/price_analytics.git
cd price_analytics
docker compose up -d --build
```

Проверка состояния всех контейнеров:

```powershell
docker compose ps -a
```

После перехода сервисов в состояние `healthy` / `Up` доступны:

| Сервис | Адрес | Учётные данные / Назначение |
|---|---|---|
| **Веб-дашборд и API** | http://127.0.0.1:18080/ | Интерфейс менеджера: рынок, сводка по 14 SKU, журнал, проверка матчей, встроенный Superset |
| **OpenAPI / Swagger** | http://127.0.0.1:18080/docs | Интерактивная документация REST API |
| **Apache Superset (BI)** | http://127.0.0.1:18088/superset/dashboard/merliontech-cp2/ | Логин: `admin`, пароль: `barni-demo` |
| **PostgreSQL 16** | `127.0.0.1:18432` | БД `barni`, логин `barni`, пароль `barni-demo` (`DATABASE_URL` в `compose.yaml`) |
| **ClickHouse** | http://127.0.0.1:18123 | БД `barni`, логин `barni`, пароль `barni-demo` |

### Первый запуск сбора данных в Docker

Пять учебных HTML-витрин находятся в архиве организаторов. После запуска Compose скопируйте выданный архив в смонтированный каталог `runtime/` и один раз импортируйте страницы. Замените путь к архиву на свой.

```powershell
Copy-Item -LiteralPath 'C:/path/to/case_archive.zip' -Destination './runtime/case.zip'
docker compose exec api python -m barni_monitor import-case /runtime/case.zip
docker compose exec api ls /runtime/fixtures
```

Команда должна показать `byte_harbor.html`, `klava_shop.html`, `mouse_store.html`, `phone.html` и `technomarket.html`. Если они уже есть, переходите к сбору.

Соберите начальный срез. Для каждого нового сбора задайте новый идентификатор или опустите `--run-id`.

```powershell
# Собрать данные по всем настроенным площадкам
docker compose exec api python -m barni_monitor collect --run-id compose-baseline

# Повторный запуск с тем же --run-id идемпотентен (дубликаты не создаются)
docker compose exec api python -m barni_monitor collect --run-id compose-baseline

# Сбор только по одному SKU (например, SKU 3 — Acer Aspire Go)
docker compose exec api python -m barni_monitor collect --sku 3
```

Если ранее использовался файл `runtime/monitor.db` (SQLite), при старте контейнера `api` данные автоматически мигрируются в пустую БД PostgreSQL. При необходимости миграцию можно запустить вручную:

```powershell
docker compose exec api python -m barni_monitor migrate-sqlite
```

### Полезные команды обслуживания Docker

```powershell
# Посмотреть логи сервисов
docker compose logs -f api spark superset

# Пересоздать дашборд и обновить вьюхи ClickHouse в Superset
docker compose exec superset python /bi/seed.py

# Остановить стенд (данные в томах postgres-data, clickhouse-data, kafka-data сохраняются)
docker compose down
```

---

## Локальный запуск без Docker-контейнера `api` (из `.venv`)

Нужны Python 3.12+ и запущенный PostgreSQL (можно поднять только базу из Compose: `docker compose up -d postgres`).

```powershell
# 1. Создайте и активируйте окружение из корня репозитория
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. Установите зависимости
python -m pip install -r requirements.txt

# 3. Задайте строку подключения (по умолчанию используется postgresql://barni:barni-demo@127.0.0.1:18432/barni)
$env:DATABASE_URL = "postgresql://barni:barni-demo@127.0.0.1:18432/barni"

# 4. Импорт HTML-витрин из архива кейса (если runtime/fixtures ещё не заполнен)
python -m barni_monitor import-case "C:/path/to/case_archive.zip"

# 5. Запуск сбора цен и веб-сервера
python -m barni_monitor collect --run-id local-baseline
python -m barni_monitor serve --port 8080 --interval-minutes 720
```

После запуска интерфейс будет доступен по адресу http://127.0.0.1:8080/ (в локальном режиме без `SUPERSET_ORIGIN` работают все встроенные графики, кроме iframe Superset). Через FastAPI/Uvicorn локально:

```powershell
uvicorn barni_monitor.fastapi_app:app --host 127.0.0.1 --port 8080
```

---

## Как работают ключевые модули

### 1. Дашборды (встроенный UI и Apache Superset)
- **Вкладка «Рынок»:** выбор любого из 14 SKU и сегмента, ввод «Нашей цены» с мгновенным пересчётом разницы в рублях и процентах, 4 KPI-карточки, горизонтальный срез цен, интерактивный SVG-график истории, карточки промо-акций, таблица сравнения с выделением лучшей цены, история характеристик и статус проверки по 36 источникам.
- **Вкладка «Сводка 14 SKU»:** сводная матрица по всему тестовому набору (минимальная/максимальная цена, лучший магазин, число площадок, разброс к нашей цене, счётчик спорных матчей) с переходом к товару по клику.
- **Вкладка «Журнал сбора»:** статусы последних запусков по площадкам, число собранных карточек, ошибки с кодами и счётчик очереди Outbox.
- **Вкладка «Проверка матчей»:** очередь `needs_review` с кнопками «Подтвердить» / «Отклонить».
- **Apache Superset (`/superset/dashboard/merliontech-cp2/`):** 4 KPI-карточки (мин. цена, средняя цена, макс. скидка, число площадок), столбчатое сравнение цен по площадкам, структура предложений по сегментам, график динамики цен и таблица актуальных предложений с нативными фильтрами по `sku` и `segment`.

### 2. Сопоставление товаров (`barni_monitor/domain.py`)
- Нормализация текста (`NFKC`, `ё → е`, конвертация `ТБ → 1024 ГБ`, унификация `256GB 12GB → 12/256 gb`).
- Проверка категории, бренда (с алиасами `Bloody → A4TECH`) и запрещённых линеек (`Pro Max` для `iPhone 18 Pro`, `Pro` / `Premier` для `Camon 50`).
- Сопоставление модели (`contains`, разделённый артикул `E1504TA ... BQ403`, компактный код `MCLGX`) + проверка контрольных атрибутов (`guards`) с русско-английскими синонимами цветов (`черн`/`black`, `графит`/`iron gray`/`graphite`, `бургунди`/`burgundy`).
- Подробности и результаты по всем 14 SKU: [docs/matching.md](docs/matching.md).

### 3. Нормализация и хранение (`domain.py`, `store.py`, `stream.py`, `storage/01-schema.sql`)
- Цены переводятся в целые минимальные единицы (`price_minor`, `old_price_minor`) через `Decimal` (`ROUND_HALF_UP`), скидки в `discount_pct`, валюты приводятся к ISO-4217 и пересчитываются в `rub_minor` при наличии курса, время — к UTC ISO-8601 (`observed_at`), характеристики — в `normalized_specs`.
- Все наблюдения сохраняются в PostgreSQL (`history`) с детерминированным ключом `event_id = SHA-256(source, external_id, run_id)` и транзакционным `outbox` в Kafka, а Spark + ClickHouse формируют аналитические витрины `bi_current` и `bi_history`.
- Подробное описание и ER-схема: [docs/normalization_and_storage.md](docs/normalization_and_storage.md).

---

## Тестирование

Для запуска автотестов нужен доступный PostgreSQL (например, `docker compose up -d postgres`). Каждый тест автоматически создаёт изолированную временную схему `test_<uuid>` и удаляет её после завершения:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

---

## Источники и расширенная настройка

| Режим | Площадки | Ритм |
|---|---|---|
| Каталоги кейса | Byte Harbor, Taktil Lab, Input Lab, HyperPocket, TechnoMarket | Каждые 12 часов и по запросу |
| Эталон | Ситилинк | Каждые 24 часа |
| Розница РФ | ОнлайнТрейд, Регард, НИКС, BigGeek, re:Store, DNS, М.Видео, Эльдорадо, Яндекс Маркет, Ozon, Wildberries, Holodilnik, Lifebook, Softmagazin, Kotofoto, Tecnostore, Beeline, Coxo | Каждые 12–24 часа |
| Трансграничная розница / Опт | AliExpress / Alibaba, 1688 | По расписанию / еженедельно |
| Telegram | `pepperru`, `skidkimt`, `Inter_sh0p`, `pcdatshop`, `NoteMarket_ru`, `TexnoPrice` | Публичные посты (≤ 14 дней) или профиль `telegram` |

- **Дополнительные карточки:** скопируйте `external.example.json` в `runtime/external.json` и укажите `sources` и при необходимости `fx` (курсы валют), `css`-селекторы или `render: true` (Playwright).
- **Переменные окружения:** см. [.env.example](.env.example). Порты переопределяются через `API_PORT`, `SUPERSET_PORT`, `CLICKHOUSE_PORT`, `POSTGRES_PORT`. Для отключения внешних сайтов в локальном демо задайте `ENABLE_EXTERNAL_SOURCES=0`.
- **Telegram-профиль:** `docker compose --profile telegram up -d --build` (требует `TG_API_ID`, `TG_API_HASH`, `TG_SESSION`, `TG_BOT_TOKEN`, `TG_CHAT_ID` в `.env`).

---

## Использованные материалы и ограничения
- Исходные материалы кейса: `Кейс1_Анализ_цен_конкурентов.docx`, `Книга кейса_МерлионТех.xlsx` (14 эталонов из листа «Товарный набор») и 5 HTML-витрин кейса.
- Внешние площадки с жёсткой антибот-защитой (`robots.txt`, HTTP 403/429, капча) не обходятся: отказ фиксируется в таблице `errors` и в статусах источников без остановки остальных площадок.
- Публичные карточки магазинов и посты Telegram используются как источники рыночных наблюдений. Адреса карточек хранятся в [public_catalog.json](barni_monitor/public_catalog.json), а ссылка на конкретное наблюдение сохраняется в поле `url`.
- Сторонние библиотеки и их версии перечислены в [requirements.txt](requirements.txt). Образы инфраструктуры зафиксированы в [compose.yaml](compose.yaml), версии Spark и Superset — в [Dockerfile](Dockerfile) и [bi/Dockerfile](bi/Dockerfile).
- При подготовке кода, тестов и документации команда использовала OpenAI Codex.
