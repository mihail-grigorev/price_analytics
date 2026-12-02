from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
from importlib.util import find_spec
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from barni_monitor import collect as jobs, sources, store
from barni_monitor.api import dispatch
from barni_monitor.domain import amount, match_offer, normalize
from barni_monitor.network import biggeek_price_details, case_iphone_details, web_offers
from barni_monitor.public_promos import parse_public_promos
from barni_monitor.sources import FIXTURES, SourceError, StructuredHTML, check_url, structured_offers
from barni_monitor.stream import price_alert

FIXTURE_DIR = sources.FIXTURE_DIR


@contextmanager
def isolated_pg_schema():
    schema = f"test_{uuid4().hex}"
    with patch.dict(os.environ, {"BARNI_PG_SCHEMA": schema}):
        try:
            yield schema
        finally:
            store.drop_schema(schema)


class DomainTest(unittest.TestCase):
    @unittest.skipUnless(find_spec("bs4"), "requires BeautifulSoup from requirements.txt")
    def test_biggeek_iphone_uses_the_physical_sim_variant_price(self):
        body = """<div class="prod-info-price__check-list">
          <div class="prod-variant-picker-ssr">
            <div data-slug="esim" data-variation-id="15" data-price="176990"></div>
            <div data-slug="nano-sim_i_esim" data-variation-id="16" data-price="188990" data-old-price="219990"></div>
          </div></div>
          <script>const item={"variantCharacteristicPicker":{"values":[
            {"variantId":15,"price":176990,"isAvailable":false},
            {"variantId":16,"price":188990,"isAvailable":true}
          ]}};</script>"""
        offer = {"name": "Apple iPhone 18 Pro 1 ТБ Бордовый", "external_id": "phone", "price": 176990}
        attributes = {}
        case_iphone_details(body, "biggeek", offer, attributes)
        self.assertEqual((offer["price"], offer["old_price"], offer["in_stock"], offer["external_id"]),
                         ("188990", "219990", True, "phone|16"))
        self.assertEqual(attributes["color"], "бургунди")
        for title in ("Apple iPhone 18 Pro 1TB Burgundy (Dual eSIM)",
                      "Apple iPhone 18 Pro Max 1TB Burgundy (SIM + eSIM)"):
            with self.subTest(title=title), self.assertRaises(SourceError):
                case_iphone_details("", "regard", {"name": title}, {})

    def test_collection_follows_alternative_card_only_when_access_is_allowed(self):
        broken, alternative = {"url": "https://regard.ru/broken"}, {"url": "https://regard.ru/alternative"}
        raw = {"external_id": "alt", "name": "Acer AG14-I71M-53GM", "price": "78560",
               "currency": "RUB", "url": alternative["url"], "method": "test", "segment": "b2c_ru"}
        for code, expected in (("ERR_DATA_NOT_FOUND", "partial"), ("ERR_ROBOTS", "failed")):
            with self.subTest(code=code), tempfile.TemporaryDirectory() as folder, isolated_pg_schema(), \
                    patch.object(store, "RUNTIME", Path(folder)), patch.dict(os.environ, {"KAFKA_BOOTSTRAP": ""}), \
                    patch.object(jobs, "discovery_items", return_value=[broken]), \
                    patch.object(jobs, "search_items", return_value=[alternative]) as lookup, \
                    patch.object(jobs, "external_offers", side_effect=[SourceError(code, "probe"), [raw]]):
                result = jobs.collect(["regard"], sku=3)
                self.assertEqual(result["status"], expected)
                self.assertEqual(bool(lookup.called), code == "ERR_DATA_NOT_FOUND")

    @unittest.skipUnless(find_spec("bs4"), "requires BeautifulSoup from requirements.txt")
    def test_microdata_uses_primary_product_and_rejects_zero_prices(self):
        body = """<main><div itemscope itemtype="https://schema.org/Product">
            <h1 itemprop="name">Notebook A</h1>
            <meta itemprop="sku" content="A1">
            <div itemprop="offers" itemscope itemtype="https://schema.org/Offer">
              <meta itemprop="priceCurrency" content="RUB">
              <meta itemprop="price" content="78560">
              <link itemprop="availability" href="https://schema.org/InStock">
            </div></div>
            <div itemscope itemtype="https://schema.org/Product">
              <span itemprop="name">Notebook B</span>
              <div itemprop="offers" itemscope itemtype="https://schema.org/Offer">
                <meta itemprop="priceCurrency" content="RUB">
                <meta itemprop="price" content="19999">
              </div></div></main>"""
        arguments = ("https://www.market777.ru/product/one/", "market777.ru", "b2c_ru")
        _, offers = web_offers(body, *arguments)
        self.assertEqual([(row["name"], row["price"], row["in_stock"]) for row in offers],
                         [("Notebook A", "78560", True)])
        self.assertEqual(web_offers(body.replace('content="78560"', 'content="0"'), *arguments)[1], [])

    def test_own_price_is_validated_persisted_and_scoped_by_sku(self):
        with tempfile.TemporaryDirectory() as folder, isolated_pg_schema(), patch.object(store, "RUNTIME", Path(folder)):
            self.assertIsNone(dispatch("GET", "/api/product/5")[2]["own_price"])
            status, _, reply = dispatch("POST", "/api/own-price/5", body={"price": "95000,50"})
            self.assertEqual(status, 200)
            self.assertEqual(reply["own_price"]["price_minor"], 9500050)
            self.assertEqual(dispatch("GET", "/api/product/5")[2]["own_price"], reply["own_price"])
            self.assertIsNone(dispatch("GET", "/api/product/6")[2]["own_price"])
            for value in ("0", "1.555", "-70", "9e4", 95000):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    dispatch("POST", "/api/own-price/5", body={"price": value})
            self.assertEqual(dispatch("POST", "/api/own-price/99", body={"price": "95000"})[0], 404)
            self.assertIsNone(dispatch("POST", "/api/own-price/5", body={"price": None})[2]["own_price"])

    def test_conflicting_phone_configuration_is_not_auto_matched(self):
        offer = {"name": "Samsung Galaxy S26 Ultra 12/512Gb чёрный", "brand": "Samsung",
                 "category": "phones", "attributes": {}}
        self.assertEqual(match_offer(offer)[:3], (5, "needs_review", "missing_or_conflicting_attributes"))
        offer["name"] = "Samsung Galaxy S26 Ultra 12/256Gb чёрный"
        self.assertEqual(match_offer(offer)[:2], (5, "auto"))
        offer["name"] = "Samsung Galaxy S26 Ultra, 12 ГБ + 256 ГБ (Чёрный)"
        self.assertEqual(match_offer(offer)[:2], (5, "auto"))

    @unittest.skipUnless(find_spec("bs4"), "requires BeautifulSoup from requirements.txt")
    def test_scoped_retail_discount_requires_a_matching_current_price(self):
        body = """<div class="prod-info-price"><div class="prod-info-price__row">87 990 ₽</div>
                 <span class="old-price">90 990</span><a href="/trade-in">Trade-in</a></div>"""
        offer = {"price": 87990, "currency": "RUB"}
        biggeek_price_details(body, offer)
        self.assertEqual(offer.get("old_price"), "90 990")
        self.assertEqual(offer.get("promo"), "Trade-in")
        other = {"price": 85000, "currency": "RUB"}
        biggeek_price_details(body, other)
        self.assertIsNone(other.get("old_price"))

    @unittest.skipUnless(find_spec("bs4"), "requires BeautifulSoup from requirements.txt")
    def test_public_telegram_requires_variant_single_price_and_recent_post(self):
        text = """
          <div class="tgme_widget_message" data-post="pepperru/1">
            <div class="tgme_widget_message_text"><b>Samsung Galaxy S26 Ultra 12/256 ГБ чёрный</b> — <b>87 990 ₽</b>
            <br>Samsung Galaxy S26 Ultra 12/512 ГБ чёрный — 99 990 ₽</div>
            <time datetime="2026-11-28T10:00:00+00:00"></time>
          </div>
          <div class="tgme_widget_message" data-post="pepperru/2">
            <div class="tgme_widget_message_text">Samsung Galaxy S26 Ultra 12/256 ГБ чёрный — 85 990 ₽</div>
            <time datetime="2026-10-28T10:00:00+00:00"></time>
          </div>
        """
        records = list(parse_public_promos(text, "pepperru", 5, datetime(2026, 12, 1, tzinfo=timezone.utc)))
        self.assertEqual([(row["event_run_id"], row["price"]) for row in records], [("telegram:pepperru/1", "87990")])

    def test_prices_are_minor_units(self):
        self.assertEqual(amount("12 999,75 ₽"), 1299975)
        self.assertEqual(amount("12 990 руб."), 1299000)
        self.assertEqual(amount("1,299.00"), 129900)
        self.assertEqual(amount("$1,299.50"), 129950)
        for price in (None, True, 0, "0.001", "NaN", "Infinity"):
            with self.subTest(price=price), self.assertRaises(ValueError):
                amount(price)

    def test_matching_handles_pro_max_exclusion_bloody_alias_reverse_memory_and_aliases(self):
        pro_max = {"name": "Apple iPhone 18 Pro Max 1Tb бургунди", "brand": "Apple",
                   "category": "phones", "attributes": {}}
        self.assertEqual(match_offer(pro_max)[:2], (None, "unmatched"))

        bloody = {"name": "Клавиатура Bloody S98 Naraka", "brand": "Bloody",
                  "category": "keyboards", "attributes": {}}
        self.assertEqual(match_offer(bloody)[:2], (14, "auto"))

        reverse_mem = {"name": "Samsung Galaxy S26 Ultra 256GB 12GB чёрный", "brand": "Samsung",
                       "category": "phones", "attributes": {}}
        self.assertEqual(match_offer(reverse_mem)[:2], (5, "auto"))

        alias_laptop = {"name": "Huawei MateBook D 16 2024 Core i7-13700H 16 ГБ 1 ТБ", "brand": "Huawei",
                        "category": "laptops", "attributes": {}}
        self.assertEqual(match_offer(alias_laptop)[:3], (2, "needs_review", "alias_and_attributes"))

        wrong_ram = {"name": "ASUS Vivobook Go 15 E1504TA-BQ403 16 ГБ 512 ГБ", "brand": "ASUS",
                     "category": "laptops", "attributes": {}}
        self.assertEqual(match_offer(wrong_ram)[:3], (1, "needs_review", "missing_or_conflicting_attributes"))

    def test_operator_review_can_be_revised_and_updates_product_view(self):
        with tempfile.TemporaryDirectory() as folder, isolated_pg_schema(), patch.object(store, "RUNTIME", Path(folder)), \
                patch.object(jobs, "FIXTURE_DIR", Path(folder)), patch.dict(os.environ, {"KAFKA_BOOTSTRAP": ""}):
            (Path(folder) / "klava_shop.html").write_text(
                '<script>const PRODUCTS=[{id:"k-rev",brand:"A4TECH",name:"A4TECH Bloody MS98",price:7290}];</script>',
                encoding="utf-8",
            )
            jobs.collect(["klava_shop"], run_id="rev-test")
            queue = dispatch("GET", "/api/review")[2]
            self.assertEqual(len(queue), 1)
            self.assertEqual(queue[0]["sku"], 13)
            self.assertEqual(dispatch("POST", "/api/review", body={
                "source": "klava_shop", "external_id": "k-rev", "sku": 13, "decision": "rejected",
            })[0], 200)
            self.assertEqual(dispatch("GET", "/api/product/13")[2]["current"], [])
            self.assertEqual(dispatch("POST", "/api/review", body={
                "source": "klava_shop", "external_id": "k-rev", "sku": 13, "decision": "accepted",
            })[0], 200)
            product = dispatch("GET", "/api/product/13")[2]
            self.assertEqual(len(product["current"]), 1)
            self.assertEqual(product["current"][0]["status"], "accepted")
            self.assertEqual(len(dispatch("GET", "/api/review/history")[2]), 1)
            self.assertEqual(dispatch("POST", "/api/review", body={
                "source": "klava_shop", "external_id": "k-rev", "sku": 13, "decision": "reset",
            })[0], 200)
            self.assertEqual(len(dispatch("GET", "/api/review")[2]), 1)
            self.assertEqual(dispatch("GET", "/api/review/history")[2], [])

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
        with isolated_pg_schema(), store.connection() as db:
            base = {"source": "store", "external_id": "id", "sku": 1, "currency": "RUB",
                    "status": "auto", "segment": "b2c_ru", "in_stock": True}
            self.assertIsNone(price_alert(db, base | {"observed_at": "1", "price_minor": 10000}))
            self.assertIsNone(price_alert(db, base | {"observed_at": "2", "price_minor": 9500}))
            next_offer = base | {"observed_at": "3", "price_minor": 8999, "event_id": "third"}
            self.assertEqual(price_alert(db, next_offer)["previous_minor"], 9500)
            self.assertIsNone(price_alert(db, next_offer))

    def test_unavailable_source_does_not_stop_next_source(self):
        with tempfile.TemporaryDirectory() as folder, isolated_pg_schema(), patch.object(store, "RUNTIME", Path(folder)), \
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
        with tempfile.TemporaryDirectory() as folder, isolated_pg_schema(), patch.object(store, "RUNTIME", Path(folder)):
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
        with tempfile.TemporaryDirectory() as folder, isolated_pg_schema(), patch.object(store, "RUNTIME", Path(folder)), \
                patch.object(jobs, "external_config", return_value={}), patch.dict(
                    os.environ, {"KAFKA_BOOTSTRAP": "", "ENABLE_EXTERNAL_SOURCES": "0"}):
            first = jobs.collect(run_id="first")
            self.assertEqual(first["status"], "ok")
            self.assertEqual(dispatch("GET", "/api/run/first")[2],
                             {"status": "ok", "completed": 5, "total": 5})
            self.assertEqual({row["source"]: row["offers"] for row in first["sources"]},
                             {"byte_harbor": 2, "klava_shop": 8, "mouse_store": 8, "phone": 8, "technomarket": 11})
            jobs.collect(run_id="first")
            with store.connection() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) AS cnt FROM history").fetchone()["cnt"], 37)
                self.assertEqual(Counter(row["result"] for row in store.coverage(db)),
                                 {"matched": 14, "not_observed": 56})
            jobs.collect(sku=3, run_id="next")
            _, _, acer = dispatch("GET", "/api/product/3")
            self.assertEqual(len(acer["history"]), 2)
            self.assertEqual(len(acer["current"]), 1)
            self.assertEqual(sum(row["registry"] == "case" for row in acer["sources"]), 26)
            self.assertEqual([row["source"] for row in acer["sources"] if row["status"] == "found"],
                             ["technomarket"])
            self.assertIn("ACER5", acer["current"][0]["promo"])
            self.assertEqual(acer["current"][0]["price_minor"], 6299000)
            self.assertIsNone(acer["current"][0]["in_stock"])
            data = dispatch("GET", "/api/coverage.csv")[2].decode("utf-8-sig")
            self.assertEqual(len(data.splitlines()), 71)
            summary = dispatch("GET", "/api/summary")[2]
            self.assertEqual(len(summary), 14)
            full_csv = dispatch("GET", "/api/matching-matrix.csv")[2].decode("utf-8-sig")
            self.assertGreaterEqual(len(full_csv.splitlines()), 15)

    def test_color_synonym_matching_normalized_specs_and_pro_exclusion(self):
        genius = normalize({
            "source": "holodilnik", "external_id": "812851",
            "name": "Мышь беспроводная Genius NX-9000BT V2-LI Iron Gray",
            "brand": "Genius", "category": "mice", "price": "1805", "currency": "RUB",
            "attributes": {"color": "графит"}, "url": "https://www.holodilnik.ru/item",
            "method": "css", "segment": "b2c_ru",
            "observed_at": "2026-12-01T15:00:00+03:00", "run_id": "norm-test",
        })
        self.assertEqual((genius["sku"], genius["status"]), (10, "auto"))
        self.assertEqual(genius["observed_at"], "2026-12-01T12:00:00.000+00:00")
        self.assertEqual(genius["normalized_specs"]["color"], "графит")

        camon_pro = {"name": "Смартфон TECNO Camon 50 Pro 12/256Gb чёрный", "brand": "TECNO",
                     "category": "phones", "attributes": {}}
        self.assertEqual(match_offer(camon_pro)[:2], (None, "unmatched"))


if __name__ == "__main__":
    unittest.main()
