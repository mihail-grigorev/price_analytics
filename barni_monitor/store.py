"""SQLite store for local delivery and operator decisions."""
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from .domain import CATALOG, dumps, now
from .sources import FIXTURES, RUNTIME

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
    return list(unique.values()), history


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
    offer = db.execute("""SELECT status, sku FROM history
        WHERE source=? AND external_id=? ORDER BY observed_at DESC, event_id DESC LIMIT 1
        """, (source, identity)).fetchone()
    if not offer or offer["status"] != "needs_review":
        raise ValueError("This offer is not in the review queue")
    if decision not in {"accepted", "rejected"} or (decision == "accepted" and sku != offer["sku"]):
        raise ValueError("Invalid review decision or candidate SKU")
    db.execute("""INSERT INTO review VALUES(?, ?, ?, ?, ?)
        ON CONFLICT(source, external_id) DO NOTHING""",
        (source, identity, sku if decision == "accepted" else None, decision, now()))
