"""Spark Kafka stream, with deterministic keys for replay-safe sinks."""
import json
import os
import sqlite3
from pathlib import Path

from barni_monitor.collect import kafka_publisher
from barni_monitor.domain import CATALOG, digest, dumps, normalize, now

BOOTSTRAP = os.getenv("KAFKA_BOOTSTRAP", "kafka:9092")
STATE = Path(os.getenv("SPARK_STATE", "./runtime/spark"))


def enrich_partition(rows, catalog):
    for row in rows:
        try:
            raw = json.loads(row.payload)
            enriched = normalize(raw, catalog)
        except (ValueError, KeyError, TypeError, ArithmeticError) as exc:
            raw = locals().get("raw")
            raw = raw if isinstance(raw, dict) else {}
            error_id = digest(row.topic, row.partition, row.offset, "ERR_INVALID_RECORD")
            yield "prices.dlq", error_id, {
                "error_id": error_id, "run_id": raw.get("run_id", ""),
                "source": raw.get("source", ""), "url": raw.get("url", ""),
                "code": "ERR_INVALID_RECORD", "detail": str(exc)[:650], "observed_at": now(),
            }
        else:
            yield "prices.enriched", enriched["event_id"], enriched
        finally:
            raw = None


def price_alert(db, offer):
    if (offer["status"] != "auto" or offer["segment"] not in {"b2c_ru", "case_fixture"} or
            offer["in_stock"] is False):
        return None
    key = (offer["source"], offer["external_id"], offer["sku"], offer["currency"])
    previous = db.execute("""SELECT observed_at, price FROM price_state WHERE
        source=? AND external_id=? AND sku=? AND currency=?""", key).fetchone()
    if previous and offer["observed_at"] <= previous[0]:
        return None
    db.execute("""INSERT INTO price_state VALUES (?, ?, ?, ?, ?, ?)
      ON CONFLICT(source, external_id, sku, currency) DO UPDATE SET
      observed_at=excluded.observed_at, price=excluded.price""",
        (*key, offer["observed_at"], offer["price_minor"]))
    if previous and offer["price_minor"] * 100 < previous[1] * 95:
        return offer | {"alert_id": digest("price_drop", offer["event_id"]),
                        "previous_minor": previous[1]}


def main():
    from pyspark.sql import SparkSession
    STATE.mkdir(parents=True, exist_ok=True)
    spark = SparkSession.builder.appName("BarniPriceEnrichment").config(
        "spark.sql.shuffle.partitions", "2").getOrCreate()
    spark.sparkContext.setLogLevel("WARN")
    reference = spark.sparkContext.broadcast(CATALOG)
    producer = kafka_publisher()

    def process(batch, _batch_id):
        errors = []

        def send(topic, key, payload):
            producer.produce(topic, key=key, value=dumps(payload).encode(),
                             on_delivery=lambda error, _: errors.append(error) if error else None)
            producer.poll(0)

        db = sqlite3.connect(STATE / "alert_state.db")
        try:
            with db:
                db.execute("""CREATE TABLE IF NOT EXISTS price_state (
                  source TEXT, external_id TEXT, sku INTEGER, currency TEXT, observed_at TEXT, price INTEGER,
                  PRIMARY KEY(source, external_id, sku, currency))""")
                enriched = batch.orderBy("timestamp", "partition", "offset").rdd.mapPartitions(
                    lambda rows: enrich_partition(rows, reference.value))
                for topic, key, event in enriched.toLocalIterator():
                    send(topic, key, event)
                    if topic == "prices.enriched" and (alert := price_alert(db, event)):
                        send("alerts.price_drop", alert["alert_id"], alert)
                if producer.flush(30) or errors:
                    raise RuntimeError(f"Kafka batch delivery failed: {errors}")
        finally:
            db.close()

    raw = spark.readStream.format("kafka").option(
        "kafka.bootstrap.servers", BOOTSTRAP).option("subscribe", "prices.raw").option(
        "startingOffsets", "earliest").load().selectExpr(
        "CAST(value AS STRING) AS payload", "topic", "partition", "offset", "timestamp",
    )
    raw.writeStream.foreachBatch(process).option(
        "checkpointLocation", str(STATE / "checkpoint")).trigger(
        processingTime="5 seconds").start().awaitTermination()


if __name__ == "__main__":
    main()
