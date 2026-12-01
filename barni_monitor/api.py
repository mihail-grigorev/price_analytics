"""Read model and manual collection facade used by both HTTP entry points."""
import csv
import io
from pathlib import Path
from urllib.parse import parse_qs

from .collect import collect
from .domain import BY_SKU, CATALOG
from .sources import FIXTURES, TELEGRAM, WEB
from .store import connection, coverage, decide, latest_and_history, review_queue

STATIC = Path(__file__).with_name("ui")
ASSETS = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
          "/style.css": ("style.css", "text/css")}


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
        }

    with connection() as db:
        if method == "GET" and path == "/health":
            db.execute("SELECT 1")
            return 200, "", {"status": "ok"}
        if method == "GET" and path.startswith("/api/product/"):
            sku = int(path.rsplit("/", 1)[-1])
            if sku not in BY_SKU:
                return 404, "", {"error": "Товар не найден"}
            current, history = latest_and_history(db, sku)
            return 200, "", {"product": BY_SKU[sku], "current": current, "history": history}
        if method == "GET" and path == "/api/audit":
            return 200, "", {
                "pending_delivery": db.execute("SELECT COUNT(*) FROM outbox WHERE delivered_at IS NULL").fetchone()[0],
                "runs": [dict(row) for row in db.execute("SELECT * FROM runs ORDER BY started_at DESC LIMIT 20")],
                "sources": [dict(row) for row in db.execute("""
                    SELECT s.*, r.started_at FROM source_runs s JOIN runs r ON r.id=s.run_id
                    ORDER BY r.started_at DESC LIMIT 60""")],
                "errors": [dict(row) for row in db.execute("SELECT * FROM errors ORDER BY observed_at DESC LIMIT 60")],
            }
        if method == "GET" and path == "/api/review":
            return 200, "", review_queue(db)
        if method == "POST" and path == "/api/review":
            fields = body or {}
            decide(db, fields.get("source"), fields.get("external_id"),
                   fields.get("sku"), fields.get("decision"))
            return 200, "", {"status": "ok"}
        if method == "GET" and path == "/api/coverage.csv":
            records = coverage(db)
            buffer = io.StringIO()
            writer = csv.DictWriter(buffer, fieldnames=records[0].keys())
            writer.writeheader()
            writer.writerows(records)
            return 200, "text/csv; charset=utf-8", buffer.getvalue().encode("utf-8-sig")
    return 404, "", {"error": "Маршрут не найден"}
