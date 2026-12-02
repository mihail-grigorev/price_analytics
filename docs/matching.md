# Сопоставление товаров тестового набора (MerlionTech)

Документ описывает алгоритм идентификации и сопоставления товаров между площадками в сервисе `barni_monitor`, реализованный в модуле [domain.py](../barni_monitor/domain.py) и справочнике эталонов [catalog.json](../barni_monitor/catalog.json), а также результаты сопоставления по всем 14 позициям тестового набора.

---

## 1. Задача и принцип работы

Эталонный набор состоит из **14 товаров** из 5 товарных категорий каталога Ситилинка (`laptops`, `phones`, `disks`, `mice`, `keyboards`). На разных площадках один и тот же товар называется по-разному: отличаются регистр, язык (`1 ТБ` / `1TB`, `Чёрный` / `Black`), порядок параметров (`12/256 ГБ` / `256GB 12GB`), сокращение бренда (`A4TECH Bloody` / `Bloody`), разделение артикула скобками (`ASUS E1504TA Vivobook Go 15 (BQ403)`) и присутствие похожих, но других модификаций (`iPhone 18 Pro Max` вместо `iPhone 18 Pro`, `ASUS X515EA-BQ1340` вместо `ASUS E1504TA-BQ403`).

Чтобы исключить ложные склейки (false positives) и при этом не терять валидные карточки, сопоставление построено как **многоступенчатый детерминированный конвейер с контрольными атрибутами (`guards`) и очередью ручной проверки (`needs_review`)**.

---

## 2. Этапы алгоритма (`match_offer`)

### Шаг 1. Предварительная текстовая нормализация (`normalized`)
Перед сравнением строки приводятся к каноническому виду:
1. Unicode-нормализация `NFKC`, перевод в нижний регистр (`casefold`), замена `ё` → `е`.
2. Унификация пар «RAM/накопитель» в обратном и прямом порядке:
   - `256GB 12GB`, `256 ГБ / 12 ГБ` → `12/256 gb`
   - `12/256Gb`, `12 ГБ + 256 ГБ` → `12/256 gb`
3. Унификация единиц объёма памяти: `1 ТБ` / `1Tb` → `1024 gb`, `5 ТБ` → `5120 gb`, `256 ГБ` → `256 gb`.
4. Удаление пунктуации кроме `/` и пробелов.

Для каждого предложения формируются два нормализованных текста:
- `identity` = `name` + `attributes.model` + `attributes.mpn` + `attributes.sku` (используется для поиска модели/артикула).
- `attributes` = `name` + `description` + `color` / `colorName` + `capacity` / `config` / `memoryShort` + `cpu` / `ram` / `ssd` + `additionalProperty` (используется для проверки характеристик).

### Шаг 2. Проверка категории, бренда и запрещённых модификаций
Для каждого из 14 эталонов `catalog.json`:
1. **Категория (`category`):** если у карточки задана категория и она не совпадает с категорией эталона, кандидат отбрасывается.
2. **Бренд (`brand_matches`):** проверяется совпадение бренда (включая таблицу синонимов `BRAND_ALIASES`: `Bloody` → `A4TECH`).
3. **Запрещённые слова (`forbidden`):** жёсткое отсечение конфликтных линеек/модификаций:
   - для `Apple iPhone 18 Pro` (`SKU 4`) исключается `pro max`;
   - для `TECNO Camon 50` (`SKU 6`) исключаются `pro`, `premier`.

### Шаг 3. Поиск модели и проверка контрольных характеристик (`guards`)
Поддерживаются три варианта совпадения идентификатора модели:
1. **Точное вхождение модели** (`contains(model, identity)`), например `Galaxy S26 Ultra`, `HDTB510EK3AA`, `AIR75-TW1-F`.
2. **Разделённая модель из двух буквенно-цифровых частей** (`split_model_match`), например `ASUS E1504TA Vivobook Go 15 Mixed Black (BQ403)` → обе части `e1504ta` и `bq403` присутствуют в `identity`.
3. **Компактное совпадение без пробелов/дефисов** (`compact_match`), если модель состоит из нескольких частей и содержит цифры (например `MCLG-X` ↔ `MCLGX`).

Если модель найдена, проверяются **контрольные характеристики (`guards_match`)** с учётом словаря синонимов `GUARD_SYNONYMS`:
- `черн` ↔ `черн`, `black`
- `графит` ↔ `графит`, `graphite`, `iron gray`, `iron grey`, `space gray`, `space grey`
- `бургунди` ↔ `бургунди`, `burgundy`, `бордов`
- `серебр` ↔ `серебр`, `silver`
- `сер` ↔ `сер`, `gray`, `grey`

При выполнении всех `guards` карточка получает статус **`auto`** (`match_method = "model_and_attributes"`, `confidence = 1.0`).

### Шаг 4. Пограничные и спорные случаи (`needs_review` и `unmatched`)
Если модель нашлась, но один из контрольных атрибутов не подтверждён или конфликтует (например, другой цвет смартфона или мыши):
- присваивается статус **`needs_review`** (`missing_or_conflicting_attributes`, `confidence = 0.79`).

Если точная модель не найдена:
- при совпадении линейки-псевдонима (`aliases`) и всех `guards` (например, `Huawei MateBook D 16 2024 Core i7-13700H 16 ГБ 1 ТБ` без `MCLG-X`) → **`needs_review`** (`alias_and_attributes`, `confidence = 0.83`);
- при нечётком сходстве `token_sort_ratio >= 0.65` (например, `ASUS X515EA-BQ1340` к `ASUS E1504TA-BQ403`) → **`needs_review`** (`fuzzy_review`, `confidence <= 0.84`);
- иначе карточка помечается **`unmatched`** (`no_eligible_model`, `confidence = 0.0`).

Оператор может подтвердить (`accepted`) или отклонить (`rejected`) спорную карточку на вкладке **«Проверка матчей»** (`POST /api/review`).

---

## 3. Результаты сопоставления на тестовом наборе (14 из 14 SKU)

### 3.1. Пять учебных витрин кейса (`matching.csv`)
В 5 учебных HTML-витринах содержится **37 карточек**, из них **14** соответствуют 14 эталонам тестового набора (100% покрытие эталонов в профильных категориях), а остальные **23** карточки не входят в тестовый набор (включая геймпады и ноутбуки других моделей; `ASUS X515EA-BQ1340` корректно выведен в `needs_review`). Полная матрица `14 × 5 = 70` пар сохранена в [matching.csv](matching.csv) и выгружается через `GET /api/coverage.csv`.

### 3.2. Кросс-площадочное сопоставление с внешними магазинами (`matching_full.csv`)
Вместе с внешними российскими площадками (`regard`, `biggeek`, `holodilnik`, `lifebook`, `softmagazin`, `kotofoto`, `tecnostore`, `beeline`, `coxo`, `eldorado`) в системе подтверждено **41 автоматическое сопоставление (`auto`)** и **5 спорных кандидатов (`needs_review`)** по всем **14 из 14 SKU** (см. [matching_full.csv](matching_full.csv) и `GET /api/matching-matrix.csv`):

| SKU | Эталон (Ситилинк) | Авто-матчи (`auto`) | Очередь проверки (`needs_review`) |
|---:|---|---|---|
| 1 | `ASUS Vivobook Go 15 E1504TA-BQ403` | `technomarket`, `regard` | `technomarket` (`ASUS X515EA-BQ1340` — другая модель) |
| 2 | `Huawei MateBook D 16 MCLG-X` | `technomarket`, `regard`, `softmagazin` | — |
| 3 | `Acer Aspire Go AG14-I71M-53GM` | `technomarket`, `regard`, `lifebook` | — |
| 4 | `Apple iPhone 18 Pro 1TB бургунди` | `phone`, `biggeek`, `regard` | — |
| 5 | `Samsung Galaxy S26 Ultra 12/256GB чёрный` | `phone`, `beeline`, `biggeek`, `holodilnik`, `regard` | `kotofoto` (синий `Blue` вместо чёрного) |
| 6 | `TECNO Camon 50 12/256GB чёрный` | `phone`, `beeline`, `tecnostore` | `regard` (`Malachite Green` вместо чёрного) |
| 7 | `Toshiba Canvio Basics HDTB510EK3AA 1TB` | `byte_harbor`, `coxo`, `eldorado`, `kotofoto`, `lifebook`, `regard` | — |
| 8 | `Seagate Expansion Portable STKM5000400 5TB` | `byte_harbor`, `coxo`, `holodilnik`, `regard`, `softmagazin` | — |
| 9 | `Logitech M240 Silent графит` | `mouse_store`, `lifebook` | `coxo`, `regard` (чёрный цвет `910-007078` вместо графита) |
| 10 | `Genius NX-9000BT V2 Iron Gray / графит` | `mouse_store`, `regard`, `holodilnik` | — |
| 11 | `HyperX Pulsefire Fuse чёрная` | `mouse_store`, `coxo` | — |
| 12 | `NuPhy AIR75-TW1-F` | `klava_shop` | — |
| 13 | `A4TECH Bloody MS98 PLUS` | `klava_shop` | — |
| 14 | `A4TECH Bloody S98 Naraka` | `klava_shop`, `regard` | — |

---

## 4. Разбор улучшений и граничных случаев

1. **Синонимы цветов (`GUARD_SYNONYMS`) и корректировка `SKU 10`:** в `holodilnik` мышь `Genius NX-9000BT V2-LI Iron Gray` передавала цвет `Iron Gray` / `графит` без слова «чёрный» и раньше ошибочно попадала в `needs_review`. После добавления словаря цветовых синонимов и уточнения контрольного атрибута `guards` для `SKU 10` карточка автоматически матчится к `SKU 10`.
2. **Исключение старших модификаций (`forbidden`):** добавлен запрет `pro` / `premier` для `TECNO Camon 50` (аналогично `pro max` для `Apple iPhone 18 Pro`), чтобы исключить ложное склеивание разных линеек.
3. **Защита от склейки разных цветов (`SKU 5`, `SKU 6`, `SKU 9`):** карточки с другим цветом (`Blue`, `Malachite Green`, `Black` вместо `Graphite`) намеренно не получают `auto`, а отправляются в очередь оператора с причиной `missing_or_conflicting_attributes`.
4. **Контроль нечётких совпадений (`SKU 1`):** `ASUS X515EA-BQ1340` имеет сходство модели `0.7222` с `ASUS E1504TA-BQ403`, поэтому изолируется в `needs_review` (`fuzzy_review`) и не искажает рыночную статистику до решения менеджера.
