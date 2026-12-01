"""SQLite store for local delivery and operator decisions."""
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from .domain import BY_SKU, CATALOG, dumps, now
from .sources import FIXTURES, RUNTIME, SUPPLEMENTAL, TELEGRAM, TELEGRAM_SOURCES, WEB

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
 id TEXT PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT, status TEXT NOT NULL,
 requested_sku INTEGER, sources TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS source_runs (
 run_id TEXT NOT NULL REFERENCES runs(id), source TEXT NOT NULL, status TEXT NOT NULL,
 offers INTEGER NOT NULL, errors INTEGER NOT NULL, PRIMARY KEY(run_id, source)
);
CREATE TABLE IF NOT EXISTS errors (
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
 topic TEXT NOT NULL, event_key TEXT NOT NULL, document TEXT NOT NULL,
 queued_at TEXT NOT NULL, delivered_at TEXT, PRIMARY KEY(topic, event_key)
);
CREATE TABLE IF NOT EXISTS own_prices (
 sku INTEGER PRIMARY KEY, price_minor INTEGER NOT NULL CHECK(price_minor > 0),
 updated_at TEXT NOT NULL
);
"""


@contextmanager
def connection(path=None):
    path = Path(path or RUNTIME / "monitor.db")
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=15)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(SCHEMA)
        with db:
            yield db
    finally:
        db.close()


def save_offer(db, offer):
    result = db.execute("""INSERT OR IGNORE INTO history
        (event_id, run_id, sku, source, external_id, observed_at, status, document)
        VALUES (:event_id, :run_id, :sku, :source, :external_id, :observed_at, :status, :document)""",
        offer | {"document": dumps(offer)})
    return result.rowcount


def own_price(db, sku):
    row = db.execute("SELECT price_minor, updated_at FROM own_prices WHERE sku=?", (sku,)).fetchone()
    return dict(row) if row else None


def save_own_price(db, sku, price_minor):
    if price_minor is None:
        db.execute("DELETE FROM own_prices WHERE sku=?", (sku,))
        return None
    updated_at = now()
    db.execute("""INSERT INTO own_prices VALUES (?, ?, ?)
        ON CONFLICT(sku) DO UPDATE SET price_minor=excluded.price_minor, updated_at=excluded.updated_at
    """, (sku, price_minor, updated_at))
    return {"price_minor": price_minor, "updated_at": updated_at}


def latest_and_history(db, sku):
    rows = db.execute("""
        SELECT h.document, r.decision, r.sku AS reviewed_sku
        FROM history h
        LEFT JOIN review r USING(source, external_id)
        WHERE (r.decision IS NULL AND h.sku=? AND h.status='auto')
           OR (r.decision='accepted' AND r.sku=?)
        ORDER BY h.observed_at, h.event_id
    """, (sku, sku))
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
    return db.execute("SELECT datetime(?) >= datetime('now', '-14 days')", (offer["observed_at"],)).fetchone()[0]


def product_source_coverage(db, sku, current, known_sources):
    found = {row["source"] for row in current}
    pending = {row["source"] for row in review_queue(db) if row["sku"] == sku}
    attempts = db.execute("""
        SELECT s.source, s.status, r.started_at, r.requested_sku, e.code, e.url
        FROM source_runs s JOIN runs r ON r.id=s.run_id
        LEFT JOIN errors e ON e.id = (
          SELECT id FROM errors WHERE run_id=s.run_id AND source=s.source ORDER BY rowid DESC LIMIT 1
        )
        WHERE (r.requested_sku=? OR r.requested_sku IS NULL)
          AND s.status<>'skipped'
        ORDER BY r.requested_sku IS NULL, r.started_at DESC, s.rowid DESC
    """, (sku,))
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


def review_queue(db):
    rows = db.execute("""
        SELECT h.document
        FROM (
          SELECT *, row_number() OVER (
            PARTITION BY source, external_id ORDER BY observed_at DESC, event_id DESC
          ) AS position FROM history
        ) h LEFT JOIN review r USING(source, external_id)
        WHERE h.position=1 AND h.status='needs_review' AND r.decision IS NULL
        ORDER BY h.observed_at DESC, h.event_id
    """)
    return [json.loads(row["document"]) for row in rows]


def decide(db, source, identity, sku, decision):
    offer = db.execute("""SELECT status, sku, document FROM history
        WHERE source=? AND external_id=? ORDER BY observed_at DESC, event_id DESC LIMIT 1
        """, (source, identity)).fetchone()
    if not offer or offer["status"] != "needs_review":
        raise ValueError("This offer is not in the review queue")
    if decision not in {"accepted", "rejected"} or (decision == "accepted" and sku != offer["sku"]):
        raise ValueError("Invalid review decision or candidate SKU")
    db.execute("""INSERT INTO review VALUES(?, ?, ?, ?, ?)
        ON CONFLICT(source, external_id) DO UPDATE SET
        sku=excluded.sku, decision=excluded.decision, reviewed_at=excluded.reviewed_at""",
        (source, identity, sku if decision == "accepted" else None, decision, now()))
    return json.loads(offer["document"])
