"""Read model and manual collection facade used by both HTTP entry points."""
import csv
import io
import json
import os
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .collect import collect, enqueue, flush_outbox, kafka_publisher
from .domain import BY_SKU, CATALOG, amount, digest
from .network import discovery_items, external_config
from .sources import FIXTURES, TELEGRAM, WEB
from .store import (
    catalog_summary, connection, coverage, decide, full_coverage, latest_and_history, own_price,
    product_source_coverage, review_history, review_queue, save_own_price, sync_clickhouse,
)

STATIC = Path(__file__).with_name("ui")
ASSETS = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
          "/style.css": ("style.css", "text/css")}


def superset_origin():
    url = os.getenv("SUPERSET_ORIGIN", "").rstrip("/")
    origin = urlsplit(url)
    if origin.scheme in {"http", "https"} and origin.hostname and not (
        origin.path or origin.query or origin.fragment or origin.username or origin.password
    ) and not any(ch.isspace() or ch in ";'\"" for ch in url):
        return url
    return ""


def content_policy():
    origin = superset_origin()
    return "default-src 'self'; style-src 'self'; script-src 'self'; frame-src " + (origin or "'none'")


def dispatch(method, path, query="", body=None):
    if method == "GET" and path in ASSETS:
        filename, media = ASSETS[path]
        return 200, media + "; charset=utf-8", (STATIC / filename).read_bytes()

    args = parse_qs(query)
    if method == "POST" and path == "/api/collect":
        sku = int(args["sku"][0]) if "sku" in args else None
        return 200, "", collect(sku=sku, run_id=args.get("run_id", [None])[0])
    if method == "GET" and path == "/api/catalog":
        return 200, "", CATALOG
    if method == "GET" and path == "/api/sources":
        return 200, "", {
            "fixtures": {key: value[0] for key, value in FIXTURES.items()},
            "web": WEB, "telegram": TELEGRAM,
            "superset_origin": superset_origin(),
        }

    with connection() as db:
        if method == "GET" and path == "/health":
            db.execute("SELECT 1")
            return 200, "", {"status": "ok"}
        if method == "GET" and path.startswith("/api/run/"):
            run_id = path.rsplit("/", 1)[-1]
            row = db.execute("SELECT status, sources FROM runs WHERE id=%s", (run_id,)).fetchone()
            if row is None:
                return 200, "", {"status": "queued", "completed": 0}
            completed = db.execute("SELECT count(*) AS cnt FROM source_runs WHERE run_id=%s", (run_id,)).fetchone()["cnt"]
            return 200, "", {"status": row["status"], "completed": completed, "total": len(json.loads(row["sources"]))}
        if method == "POST" and path.startswith("/api/own-price/"):
            sku = int(path.rsplit("/", 1)[-1])
            if sku not in BY_SKU:
                return 404, "", {"error": "Товар не найден"}
            if not isinstance(body, dict) or "price" not in body:
                raise ValueError("Укажите цену в рублях")
            value = body["price"]
            if value is not None and (not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,12}(?:[.,][0-9]{1,2})?", value)):
                raise ValueError("Введите цену в рублях с точностью до двух знаков после запятой")
            return 200, "", {"own_price": save_own_price(db, sku, None if value is None else amount(value))}
        if method == "GET" and path.startswith("/api/product/"):
            sku = int(path.rsplit("/", 1)[-1])
            if sku not in BY_SKU:
                return 404, "", {"error": "Товар не найден"}
            current, history = latest_and_history(db, sku)
            config = external_config()
            known_sources = {source: item["url"] for source in WEB
                             if (item := next(discovery_items(source, sku, config), None))}
            return 200, "", {"product": BY_SKU[sku], "current": current, "history": history, "own_price": own_price(db, sku),
                             "sources": product_source_coverage(db, sku, current, known_sources)}
        if method == "GET" and path == "/api/audit":
            return 200, "", {
                "pending_delivery": db.execute("SELECT COUNT(*) AS cnt FROM outbox WHERE delivered_at IS NULL").fetchone()["cnt"],
                "runs": [dict(row) for row in db.execute(
                    "SELECT id, started_at, finished_at, status, requested_sku, sources FROM runs ORDER BY started_at DESC LIMIT 20"
                )],
                "sources": [dict(row) for row in db.execute("""
                    SELECT s.run_id, s.source, s.status, s.offers, s.errors, r.started_at
                    FROM source_runs s JOIN runs r ON r.id=s.run_id
                    ORDER BY r.started_at DESC, s.seq DESC LIMIT 60""")],
                "errors": [dict(row) for row in db.execute(
                    "SELECT id, run_id, source, code, detail, url, observed_at FROM errors ORDER BY observed_at DESC, seq DESC LIMIT 60"
                )],
            }
        if method == "GET" and path == "/api/review":
            return 200, "", review_queue(db)
        if method == "GET" and path == "/api/review/history":
            return 200, "", review_history(db)
        if method == "GET" and path == "/api/summary":
            return 200, "", catalog_summary(db)
        if method == "GET" and path == "/api/coverage.csv":
            records = coverage(db)
            buffer = io.StringIO()
            writer = csv.DictWriter(buffer, fieldnames=records[0].keys())
            writer.writeheader()
            writer.writerows(records)
            return 200, "text/csv; charset=utf-8", buffer.getvalue().encode("utf-8-sig")
        if method == "GET" and path == "/api/matching-matrix.csv":
            records = full_coverage(db)
            buffer = io.StringIO()
            fields = ["sku", "product", "category", "source", "segment", "status", "method",
                      "confidence", "external_id", "offer", "price_rub", "in_stock", "url"]
            writer = csv.DictWriter(buffer, fieldnames=fields)
            writer.writeheader()
            writer.writerows(records)
            return 200, "text/csv; charset=utf-8", buffer.getvalue().encode("utf-8-sig")
        if method == "POST" and path == "/api/review":
            fields = body or {}
            offer_doc = decide(db, fields.get("source"), fields.get("external_id"),
                               fields.get("sku"), fields.get("decision"))
            producer = kafka_publisher() if fields.get("decision") == "accepted" else None
            if producer is not None:
                accepted = offer_doc | {
                    "status": "accepted",
                    "match_method": "operator",
                    "event_id": digest(offer_doc["source"], offer_doc["external_id"], offer_doc["run_id"], "accepted"),
                }
                enqueue(db, producer, "prices.enriched", accepted["event_id"], accepted)
            review_flusher = producer
        else:
            return 404, "", {"error": "Маршрут не найден"}
    if review_flusher is not None:
        flush_outbox(review_flusher)
    if method == "POST" and path == "/api/review" and os.getenv("CLICKHOUSE_URL"):
        try:
            sync_clickhouse()
        except Exception:
            pass
    return 200, "", {"status": "ok"}
