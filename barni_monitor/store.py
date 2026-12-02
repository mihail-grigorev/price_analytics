"""PostgreSQL store for collection runs, offer history, outbox, and operator decisions."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
from threading import Lock
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from .domain import BY_SKU, CATALOG, dumps, now
from .sources import FIXTURES, RUNTIME, SUPPLEMENTAL, TELEGRAM, TELEGRAM_SOURCES, WEB

DEFAULT_DSN = "postgresql://barni:barni-demo@127.0.0.1:18432/barni"
_SCHEMA_LOCK = Lock()
_INITIALIZED = set()

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
 id TEXT PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT, status TEXT NOT NULL,
 requested_sku INTEGER, sources TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS source_runs (
 seq BIGSERIAL NOT NULL,
 run_id TEXT NOT NULL REFERENCES runs(id), source TEXT NOT NULL, status TEXT NOT NULL,
 offers INTEGER NOT NULL, errors INTEGER NOT NULL, PRIMARY KEY(run_id, source)
);
CREATE TABLE IF NOT EXISTS errors (
 seq BIGSERIAL NOT NULL,
 id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id), source TEXT NOT NULL,
 code TEXT NOT NULL, detail TEXT NOT NULL, url TEXT, observed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS history (
 event_id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id), sku INTEGER,
 source TEXT NOT NULL, external_id TEXT NOT NULL, observed_at TEXT NOT NULL,
 status TEXT NOT NULL, document TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS history_sku_at ON history(sku, observed_at);
CREATE INDEX IF NOT EXISTS history_offer_at ON history(source, external_id, observed_at);
CREATE TABLE IF NOT EXISTS review (
 source TEXT NOT NULL, external_id TEXT NOT NULL, sku INTEGER, decision TEXT NOT NULL,
 reviewed_at TEXT NOT NULL, PRIMARY KEY(source, external_id)
);
CREATE TABLE IF NOT EXISTS outbox (
 seq BIGSERIAL NOT NULL,
 topic TEXT NOT NULL, event_key TEXT NOT NULL, document TEXT NOT NULL,
 queued_at TEXT NOT NULL, delivered_at TEXT, PRIMARY KEY(topic, event_key)
);
CREATE TABLE IF NOT EXISTS own_prices (
 sku INTEGER PRIMARY KEY, price_minor BIGINT NOT NULL CHECK(price_minor > 0),
 updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS price_state (
 source TEXT NOT NULL, external_id TEXT NOT NULL, sku INTEGER NOT NULL, currency TEXT NOT NULL,
 observed_at TEXT NOT NULL, price BIGINT NOT NULL,
 PRIMARY KEY(source, external_id, sku, currency)
);
CREATE TABLE IF NOT EXISTS sent_alerts (
 id TEXT PRIMARY KEY
);
CREATE OR REPLACE VIEW v_price_history AS
SELECT
 h.event_id,
 h.run_id,
 COALESCE(r.sku, h.sku) AS sku,
 h.source,
 h.external_id,
 CASE WHEN r.decision = 'accepted' THEN 'accepted' ELSE h.status END AS effective_status,
 h.observed_at::timestamptz AS observed_at,
 h.document::jsonb->>'name' AS name,
 h.document::jsonb->>'brand' AS brand,
 h.document::jsonb->>'segment' AS segment,
 h.document::jsonb->>'currency' AS currency,
 ((h.document::jsonb->>'price_minor')::bigint / 100.0) AS price,
 ((h.document::jsonb->>'old_price_minor')::bigint / 100.0) AS old_price,
 ((h.document::jsonb->>'rub_minor')::bigint / 100.0) AS price_rub,
 (h.document::jsonb->>'discount_pct')::double precision AS discount_pct,
 (h.document::jsonb->>'in_stock')::boolean AS in_stock,
 h.document::jsonb->>'promo' AS promo,
 h.document::jsonb->>'match_method' AS match_method,
 (h.document::jsonb->>'confidence')::double precision AS confidence,
 h.document::jsonb->'attributes' AS attributes,
 h.document::jsonb->'normalized_specs' AS normalized_specs,
 h.document::jsonb->>'url' AS url
FROM history h
LEFT JOIN review r USING (source, external_id);
CREATE OR REPLACE VIEW v_current_offers AS
SELECT DISTINCT ON (sku, source, external_id)
 sku, source, external_id, effective_status, observed_at, name, brand, segment,
 currency, price, old_price, price_rub, discount_pct, in_stock, promo,
 match_method, confidence, attributes, normalized_specs, url
FROM v_price_history
WHERE effective_status IN ('auto', 'accepted') AND sku IS NOT NULL
ORDER BY sku, source, external_id, observed_at DESC, event_id DESC;
"""


def resolve_dsn(dsn=None):
    """Return the PostgreSQL connection URI from override, env, or local Compose default."""
    return dsn or os.getenv("DATABASE_URL") or DEFAULT_DSN


def resolve_schema(schema=None):
    """Return the active PostgreSQL schema name."""
    return schema or os.getenv("BARNI_PG_SCHEMA") or "public"


def _connect(target_dsn, schema):
    if schema == "public":
        return psycopg.connect(target_dsn, row_factory=dict_row)
    with psycopg.connect(target_dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(schema)))
    return psycopg.connect(
        target_dsn,
        row_factory=dict_row,
        options=f"-c search_path={schema}",
    )


def ensure_schema(target_dsn, schema):
    """Create tables and indexes once per (dsn, schema)."""
    key = (target_dsn, schema)
    if key in _INITIALIZED:
        return
    with _SCHEMA_LOCK:
        if key in _INITIALIZED:
            return
        with _connect(target_dsn, schema) as db:
            db.execute(SCHEMA)
        _INITIALIZED.add(key)


def drop_schema(schema, dsn=None):
    """Drop an isolated test schema and clear its initialization cache entry."""
    target = resolve_dsn(dsn)
    with _SCHEMA_LOCK:
        _INITIALIZED.discard((target, schema))
        with psycopg.connect(target, autocommit=True) as db:
            db.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))


@contextmanager
def connection(dsn=None, schema=None):
    """Yield a transactional PostgreSQL connection with dict rows."""
    target = resolve_dsn(dsn)
    active_schema = resolve_schema(schema)
    ensure_schema(target, active_schema)
    with _connect(target, active_schema) as db:
        yield db


def migrate_sqlite(path=None, dsn=None, schema=None, only_if_empty=False):
    """Copy legacy SQLite monitor.db records into PostgreSQL idempotently."""
    sqlite_path = Path(path or RUNTIME / "monitor.db")
    if not sqlite_path.exists():
        return {"migrated": False, "reason": "missing"}
    with connection(dsn, schema) as pg:
        if only_if_empty and pg.execute("SELECT 1 FROM runs LIMIT 1").fetchone():
            return {"migrated": False, "reason": "non_empty"}
        src = sqlite3.connect(sqlite_path)
        src.row_factory = sqlite3.Row
        counts = {}
        try:
            queries = [
                ("runs", "SELECT id, started_at, finished_at, status, requested_sku, sources FROM runs ORDER BY started_at, id",
                 "INSERT INTO runs (id, started_at, finished_at, status, requested_sku, sources) VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING"),
                ("source_runs", "SELECT run_id, source, status, offers, errors FROM source_runs ORDER BY rowid",
                 "INSERT INTO source_runs (run_id, source, status, offers, errors) VALUES (%s, %s, %s, %s, %s) ON CONFLICT (run_id, source) DO NOTHING"),
                ("errors", "SELECT id, run_id, source, code, detail, url, observed_at FROM errors ORDER BY rowid",
                 "INSERT INTO errors (id, run_id, source, code, detail, url, observed_at) VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING"),
                ("history", "SELECT event_id, run_id, sku, source, external_id, observed_at, status, document FROM history ORDER BY observed_at, event_id",
                 "INSERT INTO history (event_id, run_id, sku, source, external_id, observed_at, status, document) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (event_id) DO NOTHING"),
                ("review", "SELECT source, external_id, sku, decision, reviewed_at FROM review",
                 "INSERT INTO review (source, external_id, sku, decision, reviewed_at) VALUES (%s, %s, %s, %s, %s) ON CONFLICT (source, external_id) DO NOTHING"),
                ("outbox", "SELECT topic, event_key, document, queued_at, delivered_at FROM outbox ORDER BY queued_at, rowid",
                 "INSERT INTO outbox (topic, event_key, document, queued_at, delivered_at) VALUES (%s, %s, %s, %s, %s) ON CONFLICT (topic, event_key) DO NOTHING"),
                ("own_prices", "SELECT sku, price_minor, updated_at FROM own_prices",
                 "INSERT INTO own_prices (sku, price_minor, updated_at) VALUES (%s, %s, %s) ON CONFLICT (sku) DO NOTHING"),
            ]
            with pg.cursor() as cur:
                for table, select_sql, insert_sql in queries:
                    rows = [tuple(row) for row in src.execute(select_sql)]
                    if rows:
                        cur.executemany(insert_sql, rows)
                    counts[table] = len(rows)
        finally:
            src.close()
        return {"migrated": True, "counts": counts}


def save_offer(db, offer):
    result = db.execute(
        """INSERT INTO history
           (event_id, run_id, sku, source, external_id, observed_at, status, document)
           VALUES (%(event_id)s, %(run_id)s, %(sku)s, %(source)s, %(external_id)s, %(observed_at)s, %(status)s, %(document)s)
           ON CONFLICT (event_id) DO NOTHING""",
        offer | {"document": dumps(offer)},
    )
    return result.rowcount


def own_price(db, sku):
    row = db.execute("SELECT price_minor, updated_at FROM own_prices WHERE sku=%s", (sku,)).fetchone()
    return dict(row) if row else None


def save_own_price(db, sku, price_minor):
    if price_minor is None:
        db.execute("DELETE FROM own_prices WHERE sku=%s", (sku,))
        return None
    updated_at = now()
    db.execute(
        """INSERT INTO own_prices (sku, price_minor, updated_at) VALUES (%s, %s, %s)
           ON CONFLICT(sku) DO UPDATE SET price_minor=EXCLUDED.price_minor, updated_at=EXCLUDED.updated_at""",
        (sku, price_minor, updated_at),
    )
    return {"price_minor": price_minor, "updated_at": updated_at}


def latest_and_history(db, sku):
    rows = db.execute(
        """
        SELECT h.document, r.decision, r.sku AS reviewed_sku
        FROM history h
        LEFT JOIN review r USING(source, external_id)
        WHERE (r.decision IS NULL AND h.sku=%s AND h.status='auto')
           OR (r.decision='accepted' AND r.sku=%s)
        ORDER BY h.observed_at, h.event_id
        """,
        (sku, sku),
    )
    unique = {}
    history = []
    for row in rows:
        offer = json.loads(row["document"])
        if row["decision"] == "accepted":
            offer.update(sku=row["reviewed_sku"], status="accepted", match_method="operator")
        unique[offer["source"], offer["external_id"]] = offer
        history.append(offer)
    return [offer for offer in unique.values() if active_offer(db, offer)], history


def active_offer(db, offer):
    if offer["segment"] not in TELEGRAM.values():
        return True
    row = db.execute(
        "SELECT (%s::timestamptz >= NOW() - INTERVAL '14 days') AS active",
        (offer["observed_at"],),
    ).fetchone()
    return bool(row["active"])


def product_source_coverage(db, sku, current, known_sources):
    found = {row["source"] for row in current}
    pending = {row["source"] for row in review_queue(db) if row["sku"] == sku}
    attempts = db.execute(
        """
        SELECT s.source, s.status, r.started_at, r.requested_sku, e.code, e.url
        FROM source_runs s JOIN runs r ON r.id=s.run_id
        LEFT JOIN errors e ON e.id = (
          SELECT id FROM errors WHERE run_id=s.run_id AND source=s.source ORDER BY seq DESC LIMIT 1
        )
        WHERE (r.requested_sku=%s OR r.requested_sku IS NULL)
          AND s.status<>'skipped'
        ORDER BY r.requested_sku IS NULL, r.started_at DESC, s.seq DESC
        """,
        (sku,),
    )
    latest = {}
    for row in attempts:
        if row["requested_sku"] is None and row["source"] in WEB and row["source"] not in known_sources:
            continue
        latest.setdefault(row["source"], row)
    items = [
        *((source, parts[0], "case_fixture", None) for source, parts in FIXTURES.items()),
        *((source, parts[0], parts[2], f"https://{parts[1]}/") for source, parts in WEB.items()),
        *((source, f"@{channel}", TELEGRAM[channel], f"https://t.me/s/{channel}")
          for source, channel in TELEGRAM_SOURCES.items()),
    ]
    result = []
    for source, label, segment, url in items:
        attempt = latest.get(source)
        code = attempt["code"] if attempt else None
        state = "not_checked"
        if source in found:
            state = "found"
        elif source in pending:
            state = "review"
        elif source in FIXTURES and FIXTURES[source][2] != BY_SKU[sku]["category"]:
            state = "different_category"
        elif attempt:
            state = ("blocked" if code in {"ERR_ROBOTS", "ERR_ANTIBOT_BLOCKED"}
                     else "variant_unverified" if code == "ERR_VARIANT_UNVERIFIED"
                     else "no_price" if code == "ERR_DATA_NOT_FOUND"
                     else "unavailable" if attempt["status"] == "failed"
                     else "no_candidate" if attempt["status"] == "no_candidate" else "no_offer")
        candidate_url = known_sources.get(source) or (attempt["url"] if attempt else None)
        result.append(dict(source=source, label=label, segment=segment, url=candidate_url or url, status=state,
                           registry="additional" if source in SUPPLEMENTAL else "case",
                           last_checked=attempt["started_at"] if attempt else None, code=code))
    return result


def coverage(db):
    result = []
    for product in CATALOG:
        current, _ = latest_and_history(db, product["sku"])
        for source in FIXTURES:
            found = [row for row in current if row["source"] == source]
            result.append({
                "sku": product["sku"], "product": product["name"], "source": source,
                "result": "matched" if found else "not_observed",
                "offer": " | ".join(row["name"] for row in found),
                "method": " | ".join(row["match_method"] for row in found),
                "external_id": " | ".join(row["external_id"] for row in found),
            })
    return result


def full_coverage(db):
    """Return all matched and pending-review offers across all sources for every catalog SKU."""
    pending = review_queue(db)
    result = []
    for product in CATALOG:
        sku = product["sku"]
        current, _ = latest_and_history(db, sku)
        for row in current:
            result.append({
                "sku": sku, "product": f"{product['brand']} {product['model']}",
                "category": product["category"], "source": row["source"],
                "segment": row["segment"], "status": row["status"],
                "method": row["match_method"], "confidence": row["confidence"],
                "external_id": row["external_id"], "offer": row["name"],
                "price_rub": None if row["rub_minor"] is None else round(row["rub_minor"] / 100, 2),
                "in_stock": row["in_stock"], "url": row["url"],
            })
        for row in pending:
            if row["sku"] == sku:
                result.append({
                    "sku": sku, "product": f"{product['brand']} {product['model']}",
                    "category": product["category"], "source": row["source"],
                    "segment": row["segment"], "status": "needs_review",
                    "method": row["match_method"], "confidence": row["confidence"],
                    "external_id": row["external_id"], "offer": row["name"],
                    "price_rub": None if row["rub_minor"] is None else round(row["rub_minor"] / 100, 2),
                    "in_stock": row["in_stock"], "url": row["url"],
                })
    return result


def catalog_summary(db):
    """Aggregate market snapshot across all 14 catalog SKUs for the overview dashboard."""
    pending = review_queue(db)
    summary = []
    for product in CATALOG:
        sku = product["sku"]
        current, history = latest_and_history(db, sku)
        retail = [
            row for row in current
            if row["segment"] in {"b2c_ru", "reference"} and row["rub_minor"] is not None
        ]
        in_stock_retail = [row for row in retail if row["in_stock"] is True]
        comparable = in_stock_retail or retail or [row for row in current if row["rub_minor"] is not None]
        best = min(comparable, key=lambda row: row["rub_minor"]) if comparable else None
        highest = max(comparable, key=lambda row: row["rub_minor"]) if comparable else None
        own = own_price(db, sku)
        promos = sum(1 for row in current if (row.get("discount_pct") or 0) > 0 or row.get("promo"))
        summary.append({
            "sku": sku,
            "category": product["category"],
            "brand": product["brand"],
            "model": product["model"],
            "name": product["name"],
            "sources_count": len({row["source"] for row in current}),
            "retail_count": len({row["source"] for row in retail}),
            "history_count": len(history),
            "review_count": sum(1 for row in pending if row["sku"] == sku),
            "promos_count": promos,
            "own_price_minor": own["price_minor"] if own else None,
            "min_price_minor": best["rub_minor"] if best else None,
            "max_price_minor": highest["rub_minor"] if highest else None,
            "best_source": best["source"] if best else None,
            "best_in_stock": best["in_stock"] if best else None,
        })
    return summary


def _clickhouse_exec(base_url, password, sql_text, body=b""):
    url = f"{base_url.rstrip('/')}/?{urlencode({'query': sql_text})}"
    req = Request(
        url, data=body, method="POST",
        headers={"X-ClickHouse-User": "barni", "X-ClickHouse-Key": password},
    )
    with urlopen(req, timeout=15) as resp:
        return resp.read().decode("utf-8", errors="replace")


def sync_clickhouse(dsn=None, schema=None, clickhouse_url=None, password=None):
    """Synchronize ClickHouse bi tables/views with effective PostgreSQL history + review state."""
    target_ch = clickhouse_url or os.getenv("CLICKHOUSE_URL") or "http://127.0.0.1:18123"
    ch_pass = password if password is not None else os.getenv("CLICKHOUSE_PASSWORD", "barni-demo")
    with connection(dsn, schema) as pg:
        rows = pg.execute(
            """
            SELECT h.event_id, h.run_id, h.source, h.external_id, h.sku, h.observed_at,
                   h.status, h.document, r.decision, r.sku AS reviewed_sku
            FROM history h
            LEFT JOIN review r USING (source, external_id)
            ORDER BY h.observed_at, h.event_id
            """
        ).fetchall()
    payload_lines = []
    for row in rows:
        doc = json.loads(row["document"])
        if row["decision"] == "accepted":
            doc.update(sku=row["reviewed_sku"], status="accepted", match_method="operator")
        elif row["decision"] == "rejected":
            doc.update(sku=None, status="rejected", match_method="operator")
        ts = doc["observed_at"].replace("T", " ").replace("+00:00", "").rstrip("Z")
        payload_lines.append(dumps({
            "event_id": doc["event_id"],
            "run_id": doc["run_id"],
            "source": doc["source"],
            "external_id": doc["external_id"],
            "sku": doc["sku"],
            "name": doc["name"],
            "segment": doc["segment"],
            "status": doc["status"],
            "method": doc.get("match_method") or doc.get("method") or "",
            "currency": doc["currency"],
            "price_minor": doc["price_minor"],
            "old_price_minor": doc.get("old_price_minor"),
            "rub_minor": doc.get("rub_minor"),
            "discount_pct": doc.get("discount_pct"),
            "in_stock": doc.get("in_stock"),
            "promo": doc.get("promo") or "",
            "url": doc.get("url") or "",
            "observed_at": ts,
            "document": dumps(doc),
        }))
    _clickhouse_exec(target_ch, ch_pass, "DROP VIEW IF EXISTS barni.update_current")
    _clickhouse_exec(target_ch, ch_pass, """
        CREATE MATERIALIZED VIEW barni.update_current TO barni.current_states AS
        SELECT assumeNotNull(sku) AS sku, CAST(source, 'String') AS source, external_id,
               argMaxState(document, (observed_at, event_id)) AS latest
        FROM barni.price_history
        WHERE status IN ('auto', 'accepted') AND sku IS NOT NULL
        GROUP BY sku, source, external_id
    """)
    _clickhouse_exec(target_ch, ch_pass, "TRUNCATE TABLE IF EXISTS barni.current_states")
    _clickhouse_exec(target_ch, ch_pass, "TRUNCATE TABLE IF EXISTS barni.price_history")
    if payload_lines:
        body = ("\n".join(payload_lines) + "\n").encode("utf-8")
        _clickhouse_exec(target_ch, ch_pass, "INSERT INTO barni.price_history FORMAT JSONEachRow", body)
    return {"synced": len(payload_lines)}


def review_queue(db):
    rows = db.execute(
        """
        SELECT h.document
        FROM (
          SELECT *, row_number() OVER (
            PARTITION BY source, external_id ORDER BY observed_at DESC, event_id DESC
          ) AS position FROM history
        ) h LEFT JOIN review r USING(source, external_id)
        WHERE h.position=1 AND h.status='needs_review' AND r.decision IS NULL
        ORDER BY h.observed_at DESC, h.event_id
        """
    )
    return [json.loads(row["document"]) for row in rows]


def review_history(db):
    """Return previously moderated review decisions with their latest offer metadata."""
    rows = db.execute(
        """
        SELECT r.source, r.external_id, r.sku AS reviewed_sku, r.decision, r.reviewed_at, h.document
        FROM review r
        LEFT JOIN LATERAL (
            SELECT document FROM history
            WHERE source=r.source AND external_id=r.external_id
            ORDER BY observed_at DESC, event_id DESC LIMIT 1
        ) h ON true
        ORDER BY r.reviewed_at DESC
        """
    )
    items = []
    for row in rows:
        doc = json.loads(row["document"]) if row["document"] else {}
        items.append({
            "source": row["source"],
            "external_id": row["external_id"],
            "sku": row["reviewed_sku"] if row["reviewed_sku"] is not None else doc.get("sku"),
            "candidate_sku": doc.get("sku"),
            "name": doc.get("name") or row["external_id"],
            "url": doc.get("url"),
            "match_method": doc.get("match_method"),
            "confidence": doc.get("confidence"),
            "decision": row["decision"],
            "reviewed_at": row["reviewed_at"],
        })
    return items


def decide(db, source, identity, sku, decision):
    offer = db.execute(
        """SELECT status, sku, document FROM history
           WHERE source=%s AND external_id=%s ORDER BY observed_at DESC, event_id DESC LIMIT 1""",
        (source, identity),
    ).fetchone()
    if not offer or offer["status"] != "needs_review":
        raise ValueError("This offer is not in the review queue")
    if decision == "reset":
        db.execute("DELETE FROM review WHERE source=%s AND external_id=%s", (source, identity))
        return json.loads(offer["document"])
    if decision not in {"accepted", "rejected"} or (decision == "accepted" and sku != offer["sku"]):
        raise ValueError("Invalid review decision or candidate SKU")
    db.execute(
        """INSERT INTO review (source, external_id, sku, decision, reviewed_at) VALUES(%s, %s, %s, %s, %s)
           ON CONFLICT(source, external_id) DO UPDATE SET
           sku=EXCLUDED.sku, decision=EXCLUDED.decision, reviewed_at=EXCLUDED.reviewed_at""",
        (source, identity, sku if decision == "accepted" else None, decision, now()),
    )
    return json.loads(offer["document"])
