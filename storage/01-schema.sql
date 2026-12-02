CREATE DATABASE IF NOT EXISTS barni;

CREATE TABLE IF NOT EXISTS barni.price_history (
    event_id String,
    run_id String,
    source LowCardinality(String),
    external_id String,
    sku Nullable(UInt16),
    name String,
    segment LowCardinality(String),
    status LowCardinality(String),
    method LowCardinality(String),
    currency FixedString(3),
    price_minor Int64,
    old_price_minor Nullable(Int64),
    rub_minor Nullable(Int64),
    discount_pct Nullable(Float64),
    in_stock Nullable(Bool),
    promo String,
    url String,
    observed_at DateTime64(3, 'UTC'),
    document String
) ENGINE = ReplacingMergeTree ORDER BY event_id;

CREATE TABLE IF NOT EXISTS barni.enriched_ingress (document String)
ENGINE = Kafka
SETTINGS kafka_broker_list = 'kafka:9092', kafka_topic_list = 'prices.enriched',
    kafka_group_name = 'barni_history_v1', kafka_format = 'JSONAsString',
    kafka_flush_interval_ms = 1000;

CREATE MATERIALIZED VIEW IF NOT EXISTS barni.load_price_history TO barni.price_history AS
SELECT JSONExtractString(document, 'event_id') AS event_id,
       JSONExtractString(document, 'run_id') AS run_id,
       JSONExtractString(document, 'source') AS source,
       JSONExtractString(document, 'external_id') AS external_id,
       JSONExtract(document, 'sku', 'Nullable(UInt16)') AS sku,
       JSONExtractString(document, 'name') AS name,
       JSONExtractString(document, 'segment') AS segment,
       JSONExtractString(document, 'status') AS status,
       JSONExtractString(document, 'match_method') AS method,
       JSONExtractString(document, 'currency') AS currency,
       JSONExtractInt(document, 'price_minor') AS price_minor,
       JSONExtract(document, 'old_price_minor', 'Nullable(Int64)') AS old_price_minor,
       JSONExtract(document, 'rub_minor', 'Nullable(Int64)') AS rub_minor,
       JSONExtract(document, 'discount_pct', 'Nullable(Float64)') AS discount_pct,
       JSONExtract(document, 'in_stock', 'Nullable(Bool)') AS in_stock,
       JSONExtractString(document, 'promo') AS promo,
       JSONExtractString(document, 'url') AS url,
       parseDateTime64BestEffort(JSONExtractString(document, 'observed_at'), 3, 'UTC') AS observed_at,
       document
FROM barni.enriched_ingress;

CREATE TABLE IF NOT EXISTS barni.current_states (
    sku UInt16, source String, external_id String,
    latest AggregateFunction(argMax, String, Tuple(DateTime64(3, 'UTC'), String))
) ENGINE = AggregatingMergeTree ORDER BY (sku, source, external_id);

CREATE MATERIALIZED VIEW IF NOT EXISTS barni.update_current TO barni.current_states AS
SELECT assumeNotNull(sku) AS sku, CAST(source, 'String') AS source, external_id,
       argMaxState(document, (observed_at, event_id)) AS latest
FROM barni.price_history
WHERE status IN ('auto', 'accepted') AND sku IS NOT NULL
GROUP BY sku, source, external_id;

CREATE OR REPLACE VIEW barni.bi_current AS
SELECT sku,
       transform(source,
         ['byte_harbor','klava_shop','mouse_store','phone','technomarket','citilink','onlinetrade','regard','nix','biggeek','restore','dns','mvideo','eldorado','yandex_market','ozon','wildberries','aliexpress','alibaba','1688','lifebook','market777','softmagazin','infotech','kotofoto','holodilnik','tecnostore','beeline','coxo','enter_office','telegram_pepperru','telegram_skidkimt','telegram_Inter_sh0p','telegram_pcdatshop','telegram_NoteMarket_ru','telegram_TexnoPrice'],
         ['Byte Harbor','Taktil Lab','Input Lab','HyperPocket','Technomarket','Ситилинк','ОнлайнТрейд','Регард','НИКС','BigGeek','re:Store','DNS','М.Видео','Эльдорадо','Яндекс Маркет','Ozon','Wildberries','AliExpress','Alibaba','1688','Лайфбук/Шоп','Market777','СофтМагазин','Инфотех','КотоФото','Холодильник.ру','TecnoStore','Билайн','COXO','Enter-Office','@pepperru','@skidkimt','@Inter_sh0p','@pcdatshop','@NoteMarket_ru','@TexnoPrice'],
         source
       ) AS source,
       source AS source_id,
       external_id, JSONExtractString(record, 'name') AS name,
       JSONExtractString(record, 'segment') AS segment, JSONExtractString(record, 'currency') AS currency,
       JSONExtractInt(record, 'price_minor') / 100 AS price,
       JSONExtract(record, 'old_price_minor', 'Nullable(Int64)') / 100 AS old_price,
       JSONExtract(record, 'rub_minor', 'Nullable(Int64)') / 100 AS price_rub,
       JSONExtract(record, 'discount_pct', 'Nullable(Float64)') AS discount_pct,
       JSONExtract(record, 'in_stock', 'Nullable(Bool)') AS in_stock,
       JSONExtractString(record, 'promo') AS promo,
       JSONExtractString(record, 'description') AS description,
       JSONExtractRaw(record, 'attributes') AS attributes_json,
       parseDateTime64BestEffort(JSONExtractString(record, 'observed_at'), 3, 'UTC') AS observed_at
FROM (
    SELECT sku, source, external_id, argMaxMerge(latest) AS record
    FROM barni.current_states GROUP BY sku, source, external_id
);

CREATE OR REPLACE VIEW barni.bi_history AS
SELECT assumeNotNull(sku) AS sku,
       transform(CAST(source, 'String'),
         ['byte_harbor','klava_shop','mouse_store','phone','technomarket','citilink','onlinetrade','regard','nix','biggeek','restore','dns','mvideo','eldorado','yandex_market','ozon','wildberries','aliexpress','alibaba','1688','lifebook','market777','softmagazin','infotech','kotofoto','holodilnik','tecnostore','beeline','coxo','enter_office','telegram_pepperru','telegram_skidkimt','telegram_Inter_sh0p','telegram_pcdatshop','telegram_NoteMarket_ru','telegram_TexnoPrice'],
         ['Byte Harbor','Taktil Lab','Input Lab','HyperPocket','Technomarket','Ситилинк','ОнлайнТрейд','Регард','НИКС','BigGeek','re:Store','DNS','М.Видео','Эльдорадо','Яндекс Маркет','Ozon','Wildberries','AliExpress','Alibaba','1688','Лайфбук/Шоп','Market777','СофтМагазин','Инфотех','КотоФото','Холодильник.ру','TecnoStore','Билайн','COXO','Enter-Office','@pepperru','@skidkimt','@Inter_sh0p','@pcdatshop','@NoteMarket_ru','@TexnoPrice'],
         CAST(source, 'String')
       ) AS source,
       source AS source_id,
       external_id,
       concat(transform(CAST(source, 'String'),
         ['byte_harbor','klava_shop','mouse_store','phone','technomarket','citilink','onlinetrade','regard','nix','biggeek','restore','dns','mvideo','eldorado','yandex_market','ozon','wildberries','aliexpress','alibaba','1688','lifebook','market777','softmagazin','infotech','kotofoto','holodilnik','tecnostore','beeline','coxo','enter_office','telegram_pepperru','telegram_skidkimt','telegram_Inter_sh0p','telegram_pcdatshop','telegram_NoteMarket_ru','telegram_TexnoPrice'],
         ['Byte Harbor','Taktil Lab','Input Lab','HyperPocket','Technomarket','Ситилинк','ОнлайнТрейд','Регард','НИКС','BigGeek','re:Store','DNS','М.Видео','Эльдорадо','Яндекс Маркет','Ozon','Wildberries','AliExpress','Alibaba','1688','Лайфбук/Шоп','Market777','СофтМагазин','Инфотех','КотоФото','Холодильник.ру','TecnoStore','Билайн','COXO','Enter-Office','@pepperru','@skidkimt','@Inter_sh0p','@pcdatshop','@NoteMarket_ru','@TexnoPrice'],
         CAST(source, 'String')
       ), ' / ', external_id) AS offer,
       name, segment, currency, price_minor / 100 AS price, old_price_minor / 100 AS old_price,
       rub_minor / 100 AS price_rub, discount_pct, in_stock, promo,
       JSONExtractString(document, 'description') AS description,
       JSONExtractRaw(document, 'attributes') AS attributes_json,
       observed_at
FROM barni.price_history FINAL
WHERE status IN ('auto', 'accepted') AND sku IS NOT NULL;

CREATE TABLE IF NOT EXISTS barni.dlq_errors_log (
    error_id String, code LowCardinality(String), source LowCardinality(String), document String
) ENGINE = ReplacingMergeTree ORDER BY error_id;
CREATE TABLE IF NOT EXISTS barni.dlq_ingress (document String) ENGINE = Kafka SETTINGS
    kafka_broker_list = 'kafka:9092', kafka_topic_list = 'prices.dlq',
    kafka_group_name = 'barni_dlq_v1', kafka_format = 'JSONAsString';
CREATE MATERIALIZED VIEW IF NOT EXISTS barni.load_dlq TO barni.dlq_errors_log AS
SELECT JSONExtractString(document, 'error_id') AS error_id, JSONExtractString(document, 'code') AS code,
       JSONExtractString(document, 'source') AS source, document FROM barni.dlq_ingress;

CREATE TABLE IF NOT EXISTS barni.parse_runs_log (
    run_id String, source LowCardinality(String), document String
) ENGINE = ReplacingMergeTree ORDER BY (run_id, source);
CREATE TABLE IF NOT EXISTS barni.run_ingress (document String) ENGINE = Kafka SETTINGS
    kafka_broker_list = 'kafka:9092', kafka_topic_list = 'prices.runs',
    kafka_group_name = 'barni_runs_v1', kafka_format = 'JSONAsString';
CREATE MATERIALIZED VIEW IF NOT EXISTS barni.load_runs TO barni.parse_runs_log AS
SELECT JSONExtractString(document, 'run_id') AS run_id, JSONExtractString(document, 'source') AS source,
       document FROM barni.run_ingress;
