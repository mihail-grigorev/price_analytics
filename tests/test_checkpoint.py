from collections import Counter
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from barni_monitor import collect as jobs, sources, store
from barni_monitor.api import dispatch
from barni_monitor.domain import amount, match_offer
from barni_monitor.sources import FIXTURES, SourceError, StructuredHTML, check_url, structured_offers
from barni_monitor.stream import price_alert

FIXTURE_DIR = sources.FIXTURE_DIR


class DomainTest(unittest.TestCase):
    def test_conflicting_phone_configuration_is_not_auto_matched(self):
        offer = {"name": "Samsung Galaxy S26 Ultra 12/512Gb чёрный", "brand": "Samsung",
                 "category": "phones", "attributes": {}}
        self.assertEqual(match_offer(offer)[:3], (5, "needs_review", "missing_or_conflicting_attributes"))
        offer["name"] = "Samsung Galaxy S26 Ultra 12/256Gb чёрный"
        self.assertEqual(match_offer(offer)[:2], (5, "auto"))

    def test_prices_are_minor_units(self):
        self.assertEqual(amount("12 999,75 ₽"), 1299975)
        for price in (None, True, 0, "0.001", "NaN", "Infinity"):
            with self.subTest(price=price), self.assertRaises(ValueError):
                amount(price)

    def test_jsonld_and_unknown_stock(self):
        parser = StructuredHTML()
        parser.feed("""<script type="application/ld+json">
          {"@graph": [{"@type": "Product", "name": "One item", "sku": "A1",
            "offers": [{"price": "1299.99", "priceCurrency": "RUB",
                        "availability": "https://schema.org/OutOfStock"},
                       {"price": "1300", "priceCurrency": "RUB",
                        "seller": {"name": "Another seller"}}]}]}
          </script>""")
        rows = list(structured_offers(parser, "https://www.nix.ru/item", "b2c_ru"))
        self.assertEqual([row["external_id"] for row in rows], ["A1", "A1|Another seller"])
        self.assertIs(rows[0]["in_stock"], False)
        self.assertIsNone(rows[1]["in_stock"])

    def test_url_stays_on_configured_domain(self):
        self.assertEqual(check_url("https://www.nix.ru/item", "nix.ru").hostname, "www.nix.ru")
        for url in ("http://nix.ru", "https://nix.ru.example.org/item", "https://username@nix.ru"):
            with self.subTest(url=url), self.assertRaises(SourceError):
                check_url(url, "nix.ru")

    def test_product_page_ignores_recommendations(self):
        parser = StructuredHTML()
        parser.feed("""<script type="application/ld+json">
          {"@type": "Product", "name": "Target", "offers":
           {"url": "https://www.regard.ru/target/", "price": "2500", "priceCurrency": "RUB"},
           "isRelatedTo": {"@type": "Product", "name": "Recommendation", "offers":
           {"url": "https://www.regard.ru/related", "price": "1999", "priceCurrency": "RUB"}}}
          </script>""")
        rows = list(structured_offers(parser, "https://www.regard.ru/target", "b2c_ru"))
        self.assertEqual([row["name"] for row in rows], ["Target"])

    def test_alert_threshold_and_repeated_message(self):
        import sqlite3
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("""CREATE TABLE price_state (
            source TEXT, external_id TEXT, sku INT, currency TEXT, observed_at TEXT, price INT,
            PRIMARY KEY(source, external_id, sku, currency))""")
        base = {"source": "store", "external_id": "id", "sku": 1, "currency": "RUB",
                "status": "auto", "segment": "b2c_ru", "in_stock": True}
        self.assertIsNone(price_alert(db, base | {"observed_at": "1", "price_minor": 10000}))
        self.assertIsNone(price_alert(db, base | {"observed_at": "2", "price_minor": 9500}))
        next_offer = base | {"observed_at": "3", "price_minor": 8999, "event_id": "third"}
        self.assertEqual(price_alert(db, next_offer)["previous_minor"], 9500)
        self.assertIsNone(price_alert(db, next_offer))

    def test_unavailable_source_does_not_stop_next_source(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(store, "RUNTIME", Path(folder)), \
                patch.object(jobs, "FIXTURE_DIR", Path(folder)), patch.dict(os.environ, {"KAFKA_BOOTSTRAP": ""}):
            (Path(folder) / "klava_shop.html").write_text("""
              <script>const PRODUCTS = [{id:'k1',name:'NUPHY AIR75-TW1-F',price:11990}];</script>
              """, encoding="utf-8")
            result = jobs.collect(["byte_harbor", "klava_shop"], run_id="broken")
            self.assertEqual(result["status"], "partial")
            self.assertEqual([row["status"] for row in result["sources"]], ["failed", "ok"])
            self.assertEqual(dispatch("GET", "/api/audit")[2]["errors"][0]["code"], "ERR_SOURCE_UNAVAILABLE")

    def test_broker_failure_leaves_durable_outbox(self):
        producer = object()
        with tempfile.TemporaryDirectory() as folder, patch.object(store, "RUNTIME", Path(folder)):
            with store.connection() as db:
                jobs.enqueue(db, producer, "prices.raw", "key", {"source": "test"})
            with patch.object(jobs, "publish", side_effect=RuntimeError("unavailable")):
                self.assertEqual(jobs.flush_outbox(producer), "pending")
            with patch.object(jobs, "publish") as sent:
                self.assertEqual(jobs.flush_outbox(producer), "delivered")
                sent.assert_called_once_with(producer, "prices.raw", "key", {"source": "test"})
                self.assertEqual(jobs.flush_outbox(producer), "delivered")
                self.assertEqual(sent.call_count, 1)


@unittest.skipUnless(all((FIXTURE_DIR / f"{key}.html").exists() for key in FIXTURES), "import the case ZIP first")
class FixtureIntegrationTest(unittest.TestCase):
    def test_five_sources_catalog_coverage_idempotency_and_history(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(store, "RUNTIME", Path(folder)), \
                patch.object(jobs, "external_config", return_value={}), patch.dict(os.environ, {"KAFKA_BOOTSTRAP": ""}):
            first = jobs.collect(run_id="first")
            self.assertEqual(first["status"], "ok")
            self.assertEqual({row["source"]: row["offers"] for row in first["sources"]},
                             {"byte_harbor": 2, "klava_shop": 8, "mouse_store": 8, "phone": 8, "technomarket": 11})
            jobs.collect(run_id="first")
            with store.connection() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM history").fetchone()[0], 37)
                self.assertEqual(Counter(row["result"] for row in store.coverage(db)),
                                 {"matched": 14, "not_observed": 56})
            jobs.collect(sku=3, run_id="next")
            _, _, acer = dispatch("GET", "/api/product/3")
            self.assertEqual(len(acer["history"]), 2)
            self.assertEqual(len(acer["current"]), 1)
            self.assertIn("ACER5", acer["current"][0]["promo"])
            self.assertEqual(acer["current"][0]["price_minor"], 6299000)
            self.assertIsNone(acer["current"][0]["in_stock"])
            data = dispatch("GET", "/api/coverage.csv")[2].decode("utf-8-sig")
            self.assertEqual(len(data.splitlines()), 71)


if __name__ == "__main__":
    unittest.main()
