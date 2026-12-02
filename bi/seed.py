"""Provision the ClickHouse datasets, charts and native dashboard filters."""
import json
import os
from urllib.parse import quote

import clickhouse_connect
from superset.app import create_app

SLUG = "merliontech-cp2"
TABLE_COLUMNS = ["sku", "source", "name", "price_rub", "old_price",
                 "discount_pct", "in_stock", "promo", "observed_at"]


def chart(title, kind, dataset, fields):
    stored = db.session.query(Slice).filter_by(slice_name=title).one_or_none()
    if stored is None:
        stored = Slice(slice_name=title)
        db.session.add(stored)
    stored.datasource_id = dataset.id
    stored.datasource_type = "table"
    stored.viz_type = kind
    stored.params = json.dumps({
        "datasource": f"{dataset.id}__table", "viz_type": kind, "row_limit": 1000,
        "time_range": "No filter", "adhoc_filters": [], **fields,
    })
    db.session.flush()
    return stored


def layout(kpis, bars, segments_pie, history, current):
    kpi_ids = [f"CHART-KPI-{i}" for i in range(len(kpis))]
    return {
        "DASHBOARD_VERSION_KEY": "v2",
        "ROOT_ID": {"id": "ROOT_ID", "type": "ROOT", "children": ["GRID_ID"]},
        "GRID_ID": {
            "id": "GRID_ID", "type": "GRID",
            "children": ["ROW-KPI", "ROW-TOP", "ROW-HISTORY", "ROW-CURRENT"],
            "parents": ["ROOT_ID"],
        },
        "ROW-KPI": {
            "id": "ROW-KPI", "type": "ROW", "children": kpi_ids,
            "parents": ["ROOT_ID", "GRID_ID"], "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        "ROW-TOP": {
            "id": "ROW-TOP", "type": "ROW", "children": ["CHART-BARS", "CHART-SEGMENTS"],
            "parents": ["ROOT_ID", "GRID_ID"], "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        **{f"ROW-{key}": {
            "id": f"ROW-{key}", "type": "ROW", "children": [f"CHART-{key}"],
            "parents": ["ROOT_ID", "GRID_ID"], "meta": {"background": "BACKGROUND_TRANSPARENT"},
        } for key in ("HISTORY", "CURRENT")},
        **{
            f"CHART-KPI-{i}": {
                "id": f"CHART-KPI-{i}", "type": "CHART", "children": [],
                "parents": ["ROOT_ID", "GRID_ID", "ROW-KPI"],
                "meta": {"chartId": item.id, "sliceName": item.slice_name, "width": 3, "height": 22},
            } for i, item in enumerate(kpis)
        },
        "CHART-BARS": {
            "id": "CHART-BARS", "type": "CHART", "children": [],
            "parents": ["ROOT_ID", "GRID_ID", "ROW-TOP"],
            "meta": {"chartId": bars.id, "sliceName": bars.slice_name, "width": 8, "height": 40},
        },
        "CHART-SEGMENTS": {
            "id": "CHART-SEGMENTS", "type": "CHART", "children": [],
            "parents": ["ROOT_ID", "GRID_ID", "ROW-TOP"],
            "meta": {"chartId": segments_pie.id, "sliceName": segments_pie.slice_name, "width": 4, "height": 40},
        },
        "CHART-HISTORY": {
            "id": "CHART-HISTORY", "type": "CHART", "children": [],
            "parents": ["ROOT_ID", "GRID_ID", "ROW-HISTORY"],
            "meta": {"chartId": history.id, "sliceName": history.slice_name, "width": 12, "height": 42},
        },
        "CHART-CURRENT": {
            "id": "CHART-CURRENT", "type": "CHART", "children": [],
            "parents": ["ROOT_ID", "GRID_ID", "ROW-CURRENT"],
            "meta": {"chartId": current.id, "sliceName": current.slice_name, "width": 12, "height": 48},
        },
    }


def filter_config(column, title, datasets, default, multi=False, allow_empty=False):
    config = {
        "id": f"NATIVE_FILTER-{column}", "name": title, "filterType": "filter_select",
        "targets": [{"datasetId": dataset.id, "column": {"name": column}} for dataset in datasets],
        "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
        "controlValues": {"multiSelect": multi, "searchAllOptions": True, "enableEmptyFilter": allow_empty},
        "cascadeParentIds": [], "type": "NATIVE_FILTER",
    }
    if default is not None:
        values = default if isinstance(default, list) else [default]
        config["defaultDataMask"] = {
            "extraFormData": {"filters": [{"col": column, "op": "IN", "val": values}]},
            "filterState": {"value": values},
        }
    return config


with create_app().app_context():
    from superset.connectors.sqla.models import SqlaTable
    from superset.extensions import db
    from superset.models.core import Database
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice

    conn = db.session.query(Database).filter_by(database_name="MerlionTech ClickHouse").one_or_none()
    if conn is None:
        conn = Database(database_name="MerlionTech ClickHouse")
        db.session.add(conn)
    password = quote(os.environ["CLICKHOUSE_PASSWORD"], safe="")
    conn.set_sqlalchemy_uri(f"clickhousedb://barni:{password}@clickhouse:8123/barni")
    db.session.flush()

    ch = clickhouse_connect.get_client(
        host="clickhouse", port=8123, username="barni", password=os.environ["CLICKHOUSE_PASSWORD"], database="barni",
    )
    ch.command("DROP VIEW IF EXISTS barni.update_current")
    ch.command("""
        CREATE MATERIALIZED VIEW barni.update_current TO barni.current_states AS
        SELECT assumeNotNull(sku) AS sku, CAST(source, 'String') AS source, external_id,
               argMaxState(document, (observed_at, event_id)) AS latest
        FROM barni.price_history
        WHERE status IN ('auto', 'accepted') AND sku IS NOT NULL
        GROUP BY sku, source, external_id
    """)
    ch.command("""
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
        )
    """)
    ch.command("""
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
        WHERE status IN ('auto', 'accepted') AND sku IS NOT NULL
    """)

    datasets = []
    for view in ("bi_history", "bi_current"):
        dataset = db.session.query(SqlaTable).filter_by(database_id=conn.id, table_name=view).one_or_none()
        if dataset is None:
            dataset = SqlaTable(database_id=conn.id, schema="barni", table_name=view)
            db.session.add(dataset)
            db.session.flush()
        dataset.fetch_metadata()
        datasets.append(dataset)
    history, current = datasets

    avg_metric = {"expressionType": "SQL", "sqlExpression": "AVG(price_rub)", "label": "Цена, ₽",
                  "optionName": "avg_price_rub", "hasCustomLabel": True}
    min_metric = {"expressionType": "SQL", "sqlExpression": "MIN(price_rub)", "label": "Мин. цена, ₽",
                  "optionName": "min_price_rub", "hasCustomLabel": True}
    disc_metric = {"expressionType": "SQL", "sqlExpression": "MAX(discount_pct)", "label": "Макс. скидка, %",
                   "optionName": "max_discount_pct", "hasCustomLabel": True}
    cnt_metric = {"expressionType": "SQL", "sqlExpression": "COUNT(DISTINCT source)", "label": "Площадок",
                  "optionName": "sources_count", "hasCustomLabel": True}
    offers_metric = {"expressionType": "SQL", "sqlExpression": "COUNT()", "label": "Предложений",
                     "optionName": "offers_count", "hasCustomLabel": True}

    kpi_min = chart("Минимальная цена, ₽", "big_number_total", current, {
        "metric": min_metric, "header_font_size": 0.42, "subheader_font_size": 0.16,
        "subheader": "Лучшее предложение на рынке", "y_axis_format": ",.0f",
    })
    kpi_avg = chart("Средняя цена, ₽", "big_number_total", current, {
        "metric": avg_metric, "header_font_size": 0.42, "subheader_font_size": 0.16,
        "subheader": "Средняя по площадкам", "y_axis_format": ",.0f",
    })
    kpi_disc = chart("Максимальная скидка, %", "big_number_total", current, {
        "metric": disc_metric, "header_font_size": 0.42, "subheader_font_size": 0.16,
        "subheader": "Наибольший дисконт", "y_axis_format": ",.1f",
    })
    kpi_sources = chart("Площадок с ценой", "big_number_total", current, {
        "metric": cnt_metric, "header_font_size": 0.42, "subheader_font_size": 0.16,
        "subheader": "Активные источники", "y_axis_format": ",d",
    })

    bars_chart = chart("Сравнение цен по площадкам, ₽", "echarts_timeseries_bar", current, {
        "x_axis": "source", "metrics": [min_metric], "orderby": [[min_metric, True]],
        "orientation": "vertical", "show_legend": False, "show_value": True,
        "y_axis_format": ",.0f", "color_scheme": "supersetColors", "rich_tooltip": True,
    })
    segments_chart = chart("Предложения по сегментам", "pie", current, {
        "groupby": ["segment"], "metric": offers_metric, "donut": True, "innerRadius": 45,
        "outerRadius": 75, "show_labels": True, "show_legend": True, "label_type": "key_value",
        "color_scheme": "supersetColors",
    })
    history_chart = chart("История цены, ₽", "echarts_timeseries_line", history, {
        "x_axis": "observed_at", "time_grain_sqla": "PT1M",
        "metrics": [avg_metric], "groupby": ["offer"], "show_legend": True,
        "area": True, "opacity": 0.12, "markerEnabled": True, "markerSize": 6,
        "rich_tooltip": True, "y_axis_format": ",.0f", "color_scheme": "supersetColors",
    })
    current_chart = chart("Текущие цены, скидки и наличие", "table", current, {
        "query_mode": "raw", "all_columns": TABLE_COLUMNS, "server_pagination": False,
        "include_search": True, "show_cell_bars": True, "page_length": 25,
        "order_by_cols": ['["price_rub", true]'],
    })

    kpis = [kpi_min, kpi_avg, kpi_disc, kpi_sources]
    dashboard = db.session.query(Dashboard).filter_by(slug=SLUG).one_or_none()
    if dashboard is None:
        dashboard = Dashboard(slug=SLUG)
        db.session.add(dashboard)
    dashboard.dashboard_title = "MerlionTech · Мониторинг цен"
    dashboard.published = True
    dashboard.slices = [*kpis, bars_chart, segments_chart, history_chart, current_chart]
    dashboard.position_json = json.dumps(layout(kpis, bars_chart, segments_chart, history_chart, current_chart))
    dashboard.json_metadata = json.dumps({
        "color_scheme": "supersetColors",
        "native_filter_configuration": [
            filter_config("sku", "Товар · номер из книги кейса", datasets, 1),
            filter_config("segment", "Сегмент", datasets, None, multi=True, allow_empty=False),
        ],
    })
    db.session.commit()
