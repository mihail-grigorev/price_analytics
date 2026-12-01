import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from barni_monitor.domain import match_offer, normalize
from barni_monitor.network import holodilnik_details, robots, storefront_offer


class StoreAdapterTest(unittest.TestCase):
    def test_beeline_and_eldorado_storefront_extractors(self):
        beeline_html = """
        <html><head>
        <meta name="description" content="Купить Смартфон TECNO CAMON 50 12/256 ГБ Чёрный: цена 28999 руб."/>
        </head><body>
        <p class="styles-module__text_variant_display-medium">Смартфон TECNO CAMON 50 12/256 ГБ Чёрный</p>
        <p class="styles-module__text_variant_display-medium">28 999 ₽</p>
        <script>\\"article\\":\\"0900048700\\",\\"brand\\":\\"TECNO\\"</script>
        </body></html>
        """
        beeline_offer = storefront_offer(
            beeline_html, "https://moskva.beeline.ru/shop/details/smartfon-tecno-camon-50-12256-gb-chrnyi/", "beeline", "b2c_ru"
        )
        self.assertIsNotNone(beeline_offer)
        self.assertEqual(beeline_offer["price"], "28 999")
        self.assertEqual(beeline_offer["external_id"], "0900048700")
        self.assertEqual(beeline_offer["brand"], "TECNO")

        eldorado_html = """
        <html><head><title>Внешний жесткий диск 2.5" Toshiba Canvio Basics 1TB (HDTB510EK3AA) — Эльдорадо</title></head>
        <body>
          <span class="_priceMain_16q6q_42">11\xa0599 ₽</span>
          <span class="_priceOld_16q6q_53">11\xa0999 ₽</span>
          <script>\\"isOutOfStock\\":false</script>
        </body></html>
        """
        eldorado_offer = storefront_offer(eldorado_html, "https://www.eldorado.ru/products/50174819", "eldorado", "b2c_ru")
        self.assertIsNotNone(eldorado_offer)
        self.assertEqual(eldorado_offer["price"], "11\xa0599")
        self.assertEqual(eldorado_offer["old_price"], "11\xa0999")
        self.assertTrue(eldorado_offer["in_stock"])

    def test_holodilnik_details_extracts_old_price_promo_and_stock(self):
        offer = {"price": "24889", "in_stock": None, "promo": ""}
        html = '"price_old":"26990","quantity":"1","sku":"430232","tages":["-1000 руб"]'
        holodilnik_details(html, offer)
        self.assertEqual(offer["old_price"], "26990")
        self.assertEqual(offer["promo"], "-1000 руб")
        self.assertTrue(offer["in_stock"])

    def test_split_model_e1504ta_bq403_matches_auto_using_description(self):
        rec = normalize({
            "source": "regard",
            "external_id": "1057492",
            "name": "Ноутбук ASUS E1504TA Vivobook Go 15 Mixed Black (BQ403)",
            "brand": "ASUS",
            "description": "15.6 IPS, Intel N150, 8 ГБ DDR5, 256 ГБ Flash, чёрный",
            "price": "39640.00",
            "currency": "RUB",
            "in_stock": True,
            "attributes": {"sku": 1057492},
            "url": "https://www.regard.ru/product/1057492/test",
            "method": "json_ld",
            "segment": "b2c_ru",
            "observed_at": "2026-12-01T12:00:00Z",
            "run_id": "test",
        })
        self.assertEqual(match_offer(rec)[:2], (1, "auto"))

    def test_robots_follows_same_domain_redirect(self):
        robots.cache_clear()
        calls = []

        def fake_request(url):
            calls.append(url)
            if len(calls) == 1:
                raise HTTPError(url, 302, "Found", {"Location": "https://www.example.ru/robots.txt"}, None)
            return "User-agent: *\nAllow: /\n"

        with patch("barni_monitor.network.request", side_effect=fake_request):
            rules = robots("https://example.ru")
        self.assertTrue(rules.can_fetch("*", "https://example.ru/product/1"))
        self.assertEqual(len(calls), 2)
        robots.cache_clear()


if __name__ == "__main__":
    unittest.main()
