"""Provision the ClickHouse datasets, charts and native dashboard filters."""
import json
import os
from urllib.parse import quote

from superset.app import create_app

SLUG = "merliontech-cp2"
TABLE_COLUMNS = ["sku", "source", "name", "price", "currency", "old_price",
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


def layout(history, current):
    return {
        "DASHBOARD_VERSION_KEY": "v2",
        "ROOT_ID": {"id": "ROOT_ID", "type": "ROOT", "children": ["GRID_ID"]},
        "GRID_ID": {"id": "GRID_ID", "type": "GRID", "children": ["ROW-HISTORY", "ROW-CURRENT"], "parents": ["ROOT_ID"]},
        **{f"ROW-{key}": {
            "id": f"ROW-{key}", "type": "ROW", "children": [f"CHART-{key}"],
            "parents": ["ROOT_ID", "GRID_ID"], "meta": {"background": "BACKGROUND_TRANSPARENT"},
        } for key in ("HISTORY", "CURRENT")},
        **{f"CHART-{key}": {
            "id": f"CHART-{key}", "type": "CHART", "children": [],
            "parents": ["ROOT_ID", "GRID_ID", f"ROW-{key}"],
            "meta": {"chartId": item.id, "sliceName": item.slice_name, "width": 12, "height": 42},
        } for key, item in (("HISTORY", history), ("CURRENT", current))},
    }


def filter_config(column, title, datasets, default):
    return {
        "id": f"NATIVE_FILTER-{column}", "name": title, "filterType": "filter_select",
        "targets": [{"datasetId": dataset.id, "column": {"name": column}} for dataset in datasets],
        "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
        "controlValues": {"multiSelect": False, "searchAllOptions": True, "enableEmptyFilter": False},
        "defaultDataMask": {"extraFormData": {"filters": [{"col": column, "op": "IN", "val": [default]}]},
                            "filterState": {"value": [default]}},
        "cascadeParentIds": [], "type": "NATIVE_FILTER",
    }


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

    metric = {"expressionType": "SQL", "sqlExpression": "AVG(price_rub)", "label": "Цена, ₽",
              "optionName": "avg_price_rub", "hasCustomLabel": True}
    history_chart = chart("История цены, ₽", "echarts_timeseries_line", history, {
        "x_axis": "observed_at", "time_grain_sqla": None,
        "metrics": [metric], "groupby": ["offer"], "show_legend": True,
    })
    current_chart = chart("Текущие цены, скидки и наличие", "table", current, {
        "query_mode": "raw", "all_columns": TABLE_COLUMNS, "server_pagination": False,
    })
    dashboard = db.session.query(Dashboard).filter_by(slug=SLUG).one_or_none()
    if dashboard is None:
        dashboard = Dashboard(slug=SLUG)
        db.session.add(dashboard)
    dashboard.dashboard_title = "MerlionTech · Мониторинг цен"
    dashboard.published = True
    dashboard.slices = [history_chart, current_chart]
    dashboard.position_json = json.dumps(layout(history_chart, current_chart))
    dashboard.json_metadata = json.dumps({"native_filter_configuration": [
        filter_config("sku", "Товар · номер из книги кейса", datasets, 1),
        filter_config("segment", "Сегмент", datasets, "case_fixture"),
    ]})
    db.session.commit()
