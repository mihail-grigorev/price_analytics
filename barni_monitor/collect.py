"""Run isolates each source and exposes a stable replay ID."""
import json
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from datetime import datetime, timezone
from uuid import uuid4

from .domain import BY_SKU, digest, dumps, normalize, now
from .network import discovery_items, external_config, external_offers, robots, search_items
from .public_promos import public_promos
from .sources import FIXTURES, FIXTURE_DIR, TELEGRAM_SOURCES, WEB, SourceError, fixture_offers
from .store import connection, save_offer

OUTBOX_LOCK = Lock()


def kafka_publisher():
    bootstrap = os.getenv("KAFKA_BOOTSTRAP")
    if not bootstrap:
        return None
    from confluent_kafka import Producer
    return Producer({"bootstrap.servers": bootstrap, "enable.idempotence": True, "message.timeout.ms": 10000})


def publish(producer, topic, key, record):
    if producer is None:
        return
    results = []
    producer.produce(topic, key=key, value=dumps(record).encode(),
                     on_delivery=lambda error, _: results.append(error))
    if producer.flush(11) or len(results) != 1 or results[0]:
        raise RuntimeError(f"Delivery to {topic} failed")


def enqueue(db, producer, topic, key, record):
    if producer is not None:
        db.execute(
            """INSERT INTO outbox (topic, event_key, document, queued_at, delivered_at)
               VALUES (%s, %s, %s, %s, NULL) ON CONFLICT (topic, event_key) DO NOTHING""",
            (topic, key, dumps(record), now()),
        )


def flush_outbox(producer=None):
    if producer is None:
        producer = kafka_publisher()
    if producer is None:
        return "disabled"
    with OUTBOX_LOCK:
        with connection() as db:
            rows = db.execute(
                """SELECT topic, event_key, document, queued_at, delivered_at
                   FROM outbox WHERE delivered_at IS NULL
                   ORDER BY queued_at, seq LIMIT 1000"""
            ).fetchall()
        for row in rows:
            try:
                publish(producer, row["topic"], row["event_key"], json.loads(row["document"]))
            except RuntimeError:
                return "pending"
            with connection() as db:
                db.execute(
                    "UPDATE outbox SET delivered_at=%s WHERE topic=%s AND event_key=%s",
                    (now(), row["topic"], row["event_key"]),
                )
        return "pending" if len(rows) == 1000 else "delivered"


def collect(sources=None, sku=None, run_id=None, scheduled=False):
    if sku is not None and sku not in BY_SKU:
        raise ValueError(f"Unknown SKU: {sku}")
    config = external_config()
    if os.getenv("ENABLE_EXTERNAL_SOURCES") == "0":
        external = config.get("sources", {})
    elif os.getenv("ENABLE_EXTERNAL_SOURCES") == "all":
        external = [*WEB, *TELEGRAM_SOURCES]
    else:
        from .network import PUBLIC_CATALOG
        configured = list(dict.fromkeys([*PUBLIC_CATALOG, *config.get("sources", {})]))
        if os.getenv("BRAVE_SEARCH_API_KEY"):
            external = [*WEB, *TELEGRAM_SOURCES]
        else:
            external = configured or [*WEB, *TELEGRAM_SOURCES]
    selections = list(dict.fromkeys(sources or [*FIXTURES, *external]))
    if set(selections) - (FIXTURES.keys() | WEB.keys() | TELEGRAM_SOURCES.keys()):
        raise ValueError("Unknown source")
    run_id = run_id or str(uuid4())
    producer = kafka_publisher()
    old = None
    with connection() as db:
        inserted = db.execute(
            """INSERT INTO runs (id, started_at, finished_at, status, requested_sku, sources)
               VALUES (%s, %s, NULL, 'running', %s, %s)
               ON CONFLICT (id) DO NOTHING RETURNING id""",
            (run_id, now(), sku, dumps(selections)),
        ).fetchone()
        if inserted is None:
            old = dict(db.execute(
                "SELECT id, started_at, finished_at, status, requested_sku, sources FROM runs WHERE id=%s",
                (run_id,),
            ).fetchone())
            if old["requested_sku"] != sku or old["sources"] != dumps(selections):
                raise ValueError("Run ID already used with different parameters")
    if old is not None:
        old["sources"] = [dict(row) for row in source_results(run_id)]
        return old | {"delivery": flush_outbox(producer)}
    robots.cache_clear()
    if all(source in FIXTURES for source in selections):
        for source in selections:
            run_source(run_id, source, sku, config, producer, scheduled)
    else:
        with ThreadPoolExecutor(max_workers=5) as pool:
            list(pool.map(lambda source: run_source(run_id, source, sku, config, producer, scheduled), selections))
    with connection() as db:
        records = [dict(row) for row in source_results(run_id)]
        okay = sum(row["status"] in {"ok", "no_offer", "no_candidate"} for row in records)
        failures = sum(row["errors"] for row in records)
        usable = sum(row["offers"] for row in records)
        status = "ok" if not failures and okay else "partial" if usable or okay else "failed"
        result = dict(id=run_id, finished_at=now(), status=status, requested_sku=sku, sources=records)
        db.execute("UPDATE runs SET finished_at=%s, status=%s WHERE id=%s", (result["finished_at"], status, run_id))
    return result | {"delivery": flush_outbox(producer)}


def source_results(run_id):
    with connection() as db:
        return db.execute(
            "SELECT run_id, source, status, offers, errors FROM source_runs WHERE run_id=%s ORDER BY seq",
            (run_id,),
        ).fetchall()


def run_source(run_id, source, sku, config, producer, scheduled):
    errors, offers = [], 0
    checked = 0
    candidate_found = False
    confirmed = False
    observed_at = now()
    segment_name = FIXTURES[source][2] if source in FIXTURES else None
    applicable = not (sku and segment_name and BY_SKU[sku]["category"] != segment_name)
    with connection() as db:
        previous = db.execute("""SELECT r.finished_at FROM source_runs s JOIN runs r ON r.id=s.run_id
                WHERE s.source=%s AND s.status IN ('ok','partial') AND r.requested_sku IS NULL
                    AND r.finished_at IS NOT NULL
                ORDER BY r.finished_at DESC LIMIT 1""", (source,)).fetchone()
    if scheduled and source in WEB and previous:
        elapsed = datetime.now(timezone.utc) - datetime.fromisoformat(previous["finished_at"])
        applicable = elapsed.total_seconds() >= WEB[source][3] * 3600

    def failure(exc, url=None, code=None):
        code = code or getattr(exc, "code", "ERR_SOURCE_UNAVAILABLE")
        detail = str(exc)[:650]
        errors.append({
            "error_id": digest(run_id, source, code, url, detail), "run_id": run_id,
            "source": source, "code": code, "detail": detail, "url": url or "",
            "observed_at": observed_at,
        })

    def record(raw):
        nonlocal offers, candidate_found, confirmed
        envelope = raw | {"run_id": run_id, "source": source, "observed_at": raw.get("observed_at", observed_at)}
        try:
            offer = normalize(envelope)
        except (ValueError, ArithmeticError, TypeError) as exc:
            failure(exc, raw.get("url"), "ERR_INVALID_RECORD")
            return
        if sku and offer["sku"] != sku:
            return
        candidate_found = True
        confirmed |= offer["status"] == "auto"
        with connection() as db:
            offers += save_offer(db, offer)
            enqueue(db, producer, "prices.raw", offer["event_id"], envelope)

    if applicable and source in FIXTURES:
        try:
            html = (FIXTURE_DIR / f"{source}.html").read_text(encoding="utf-8-sig")
            for raw in fixture_offers(source, html):
                record(raw)
        except (OSError, SourceError) as exc:
            failure(exc, f"{source}.html")
    elif applicable and source in TELEGRAM_SOURCES:
        try:
            checked = 1
            for raw in public_promos(TELEGRAM_SOURCES[source], sku):
                record(raw)
        except Exception as exc:
            failure(exc, f"https://t.me/s/{TELEGRAM_SOURCES[source]}")
    elif applicable:
        seen = set()

        def check_items(items):
            nonlocal checked
            for item in items:
                checked += 1
                seen.add(item["url"])
                try:
                    for raw in external_offers(source, item, config):
                        record(raw)
                except Exception as exc:
                    failure(exc, item.get("url"))
                    if getattr(exc, "code", None) in {"ERR_ANTIBOT_BLOCKED", "ERR_ROBOTS"}:
                        return False
            return True

        try:
            if check_items(discovery_items(source, sku, config)) and not confirmed:
                check_items(search_items(source, sku, seen))
        except Exception as exc:
            failure(exc)

    status = "skipped" if not applicable else (
        "partial" if errors and candidate_found else "failed" if errors else
        "ok" if candidate_found else "no_offer" if checked or source in FIXTURES else "no_candidate"
    )
    with connection() as db:
        if errors:
            with db.cursor() as cur:
                cur.executemany(
                    """INSERT INTO errors (id, run_id, source, code, detail, url, observed_at)
                       VALUES (%(error_id)s, %(run_id)s, %(source)s, %(code)s, %(detail)s, %(url)s, %(observed_at)s)
                       ON CONFLICT (id) DO NOTHING""",
                    errors,
                )
        db.execute(
            "INSERT INTO source_runs (run_id, source, status, offers, errors) VALUES (%s, %s, %s, %s, %s)",
            (run_id, source, status, offers, len(errors)),
        )
        for error in errors:
            enqueue(db, producer, "prices.dlq", error["error_id"], error)
        audit = {"run_id": run_id, "source": source, "status": status, "offers": offers,
                 "errors": len(errors), "observed_at": observed_at}
        enqueue(db, producer, "prices.runs", digest(run_id, source), audit)
