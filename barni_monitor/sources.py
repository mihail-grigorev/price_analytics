"""Source registry and extraction from archived or configured public pages."""
import json
import os
import re
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlparse
from zipfile import ZipFile

FIXTURES = {
    "byte_harbor": ("Byte Harbor", "PRODUCTS", "disks", "fullName", "key"),
    "klava_shop": ("Taktil Lab", "PRODUCTS", "keyboards", "name", "id"),
    "mouse_store": ("Input Lab", "PRODUCTS", "mice", "fullName", "id"),
    "phone": ("HyperPocket", "PHONES", "phones", "name", "id"),
    "technomarket": ("Technomarket", None, "laptops", "fullName", "id"),
}
WEB = {
    "citilink": ("Ситилинк", "citilink.ru", "reference", 24),
    "onlinetrade": ("ОнлайнТрейд", "onlinetrade.ru", "b2c_ru", 12),
    "regard": ("Регард", "regard.ru", "b2c_ru", 12),
    "nix": ("НИКС", "nix.ru", "b2c_ru", 24),
    "biggeek": ("BigGeek", "biggeek.ru", "b2c_ru", 12),
    "restore": ("re:Store", "re-store.ru", "b2c_ru", 24),
    "dns": ("DNS", "dns-shop.ru", "b2c_ru", 24),
    "mvideo": ("М.Видео", "mvideo.ru", "b2c_ru", 24),
    "eldorado": ("Эльдорадо", "eldorado.ru", "b2c_ru", 24),
    "yandex_market": ("Яндекс Маркет", "market.yandex.ru", "b2c_ru", 24),
    "ozon": ("Ozon", "ozon.ru", "b2c_ru", 24),
    "wildberries": ("Wildberries", "wildberries.ru", "b2c_ru", 24),
    "aliexpress": ("AliExpress", "aliexpress.ru", "crossborder_b2c", 24),
    "alibaba": ("Alibaba", "alibaba.com", "b2b_wholesale", 168),
    "1688": ("1688", "1688.com", "b2b_wholesale", 168),
}
SUPPLEMENTAL = {
    "lifebook": ("Лайфбук/Шоп", "lifebook-shop.ru", "b2c_ru", 24),
    "market777": ("Market777", "market777.ru", "b2c_ru", 24),
    "softmagazin": ("СофтМагазин", "softmagazin.ru", "b2c_ru", 24),
    "infotech": ("Инфотех", "i-teh.com", "b2c_ru", 24),
    "kotofoto": ("КотоФото", "kotofoto.ru", "b2c_ru", 24),
    "holodilnik": ("Холодильник.ру", "holodilnik.ru", "b2c_ru", 12),
    "tecnostore": ("TecnoStore", "tecnostore.ru", "b2c_ru", 12),
    "beeline": ("Билайн", "beeline.ru", "b2c_ru", 12),
    "coxo": ("COXO", "coxo.ru", "b2c_ru", 12),
    "enter_office": ("Enter-Office", "enter-office.ru", "b2c_ru", 12),
}
WEB.update(SUPPLEMENTAL)
TELEGRAM = {
    "pepperru": "telegram_promo", "skidkimt": "telegram_promo",
    "Inter_sh0p": "telegram_promo", "pcdatshop": "telegram_promo",
    "NoteMarket_ru": "telegram_price_list", "TexnoPrice": "telegram_price_list",
}
TELEGRAM_SOURCES = {f"telegram_{channel}": channel for channel in TELEGRAM}
ROOT = Path(__file__).resolve().parents[1]
RUNTIME = Path(os.getenv("BARNI_RUNTIME", ROOT / "runtime"))
FIXTURE_DIR = Path(os.getenv("BARNI_FIXTURES", RUNTIME / "fixtures"))


class SourceError(ValueError):
    def __init__(self, code, detail):
        super().__init__(detail)
        self.code = code


def import_case(archive):
    FIXTURE_DIR.mkdir(parents=True, exist_ok=True)
    with ZipFile(archive) as source:
        for key in FIXTURES:
            filename = f"{key}.html"
            matches = [entry for entry in source.infolist() if Path(entry.filename).name == filename]
            if len(matches) != 1 or matches[0].file_size > 5_000_000:
                raise ValueError(f"Expected one HTML page under 5 MB: {filename}")
            (FIXTURE_DIR / filename).write_bytes(source.read(matches[0]))


TOKEN = re.compile(
    r"""\s+|//[^\r\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'"""
    r"""|(?:-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)|[A-Za-z_$][\w$]*|[][{}:,]"""
)
ESCAPES = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f", "v": "\v", "0": "\0"}


class Literal:
    """Parse data literals only. Source JavaScript is never executed."""

    def __init__(self, text, offset):
        self.text, self.offset = text, offset
        self.token = None
        self.advance()

    def advance(self):
        while match := TOKEN.match(self.text, self.offset):
            self.offset = match.end()
            token = match.group()
            if token.isspace() or token.startswith(("//", "/*")):
                continue
            self.token = token
            return
        self.token = None

    def take(self, expected=None):
        value = self.token
        if value is None or (expected is not None and value != expected):
            raise ValueError(f"Expected {expected or 'literal'}, got {value!r} at {self.offset}")
        self.advance()
        return value

    def read(self, depth=0):
        if depth > 30:
            raise ValueError("Literal nesting limit exceeded")
        if self.token in ("[", "{"):
            array = self.take() == "["
            closing = "]" if array else "}"
            result = [] if array else {}
            while self.token != closing:
                if array:
                    result.append(self.read(depth + 1))
                else:
                    key = self.take()
                    self.take(":")
                    result[decode_string(key) if key.startswith(("'", '"')) else key] = self.read(depth + 1)
                if self.token != ",":
                    break
                self.take(",")
            self.take(closing)
            return result
        token = self.take()
        if token.startswith(("'", '"')):
            return decode_string(token)
        if token in {"toshibaFallbackSvg", "seagateFallbackSvg"}:
            return None
        if token in {"true", "false", "null"} or token[0] in "-0123456789":
            return json.loads(token)
        raise ValueError(f"Unexpected identifier {token!r} near {self.offset}")


def decode_string(token):
    def replace(match):
        value = match.group()[1:]
        if len(value) > 1:
            return chr(int(value[1:], 16))
        return ESCAPES.get(value, value)
    return re.sub(r"\\(?:u[0-9a-fA-F]{4}|x[0-9a-fA-F]{2}|.)", replace, token[1:-1])


def fixture_offers(source, html):
    _, binding, category, name_key, id_key = FIXTURES[source]
    pattern = (rf"\bconst\s+{binding}\s*=\s*(?=\[)" if binding else
               r'\b[A-Za-z_$][\w$]*\s*=\s*(?=\[\{id:1,brand:"ASUS",model:"Vivobook Go)')
    match = re.search(pattern, html)
    if not match:
        raise SourceError("ERR_DATA_NOT_FOUND", "Catalog array not found")
    try:
        entries = Literal(html, match.end()).read()
    except ValueError as exc:
        raise SourceError("ERR_DATA_NOT_FOUND", f"Unsupported catalog literal: {exc}") from exc
    if not entries:
        raise SourceError("ERR_DATA_NOT_FOUND", "Catalog has no cards")
    for item in entries:
        if not isinstance(item, dict):
            yield {"url": f"{source}.html"}
            continue
        promo = item.get("promotion") or item.get("promo") or {}
        promo = promo if isinstance(promo, dict) else {}
        promo_items = promo.get("items")
        deal_items = item.get("dealItems")
        regular = item.get("regularPrice")
        fields = (
            "model", "category", "type", "capacity", "interface", "color", "colorName",
            "screenType", "diagonal", "cpu", "gpu", "os", "ram", "ssd", "specs",
            "config", "memoryShort", "connection", "connectionText", "switchType", "dpiText",
        )
        yield {
            "external_id": str(item.get(id_key, "")),
            "name": item.get(name_key), "brand": item.get("brand") or item.get("manufacturer"),
            "category": "gamepads" if item.get("category") == "gamepad" else category,
            "price": item.get("price", item.get("promoPrice") or regular),
            "old_price": item.get("oldPrice", regular if item.get("promoPrice") else None),
            "currency": "RUB", "in_stock": item.get("inStock"),
            "description": item.get("description") or item.get("shortDesc") or
                           item.get("briefDesc") or item.get("details"),
            "promo": " — ".join(dict.fromkeys(str(part) for part in (
                promo.get("title"), promo.get("description"), promo.get("promoCode"),
                item.get("dealName"), item.get("offerText"), item.get("promoName"),
                item.get("promoPerk"), *(promo_items if isinstance(promo_items, list) else []),
                *(deal_items if isinstance(deal_items, list) else []),
            ) if part)),
            "attributes": {field: item[field] for field in fields if field in item},
            "url": f"{source}.html", "method": "embedded_catalog", "segment": "case_fixture",
        }


class StructuredHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.documents, self.visible = [], []
        self.meta = {}
        self.canonical = None
        self._tag = None
        self._structured = False
        self._script = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "meta" and attrs.get("property") and attrs.get("content"):
            self.meta.setdefault(attrs["property"], attrs["content"])
        if tag == "link" and attrs.get("rel", "").lower() == "canonical":
            self.canonical = attrs.get("href")
        if tag in {"script", "style"}:
            self._tag = tag
            self._structured = tag == "script" and attrs.get("type") == "application/ld+json"
            self._script = []

    def handle_endtag(self, tag):
        if self._tag == tag:
            if self._structured:
                try:
                    self.documents.append(json.loads("".join(self._script)))
                except ValueError:
                    pass
            self._tag = None
            self._structured = False

    def handle_data(self, data):
        if self._structured:
            self._script.append(data)
        elif self._tag is None and data.strip():
            self.visible.append(data.strip())


def objects(node):
    if isinstance(node, dict):
        yield node
        for child in node.values():
            yield from objects(child)
    elif isinstance(node, list):
        for child in node:
            yield from objects(child)


def structured_offers(parser, url, segment):
    explicit, unaddressed = [], []
    target = urlparse(url)
    for product in objects(parser.documents):
        kind = product.get("@type", [])
        kind = [kind] if isinstance(kind, str) else kind
        if not kind or not any(str(part).rsplit("/", 1)[-1] == "Product" for part in kind):
            continue
        offers = product.get("offers") or []
        brand = product.get("brand")
        for offer in offers if isinstance(offers, list) else [offers]:
            if not isinstance(offer, dict) or offer.get("price") is None:
                continue
            availability = str(offer.get("availability", "")).rsplit("/", 1)[-1]
            seller = offer.get("seller") or {}
            seller = seller.get("name") if isinstance(seller, dict) else seller
            identity = offer.get("sku") or product.get("sku") or product.get("mpn") or url
            currency = offer.get("priceCurrency")
            specifications = offer.get("priceSpecification") or []
            if isinstance(specifications, dict):
                specifications = [specifications]
            old_price = next((spec["price"] for spec in specifications if isinstance(spec, dict)
                              and str(spec.get("priceType", "")).rsplit("/", 1)[-1] in {"ListPrice", "StrikethroughPrice"}
                              and spec.get("price") is not None and spec.get("priceCurrency", currency) == currency), None)
            record = {
                "external_id": f"{identity}|{seller}" if seller else str(identity),
                "name": product.get("name"),
                "brand": brand.get("name") if isinstance(brand, dict) else brand,
                "description": product.get("description"),
                "price": offer["price"], "currency": currency, "old_price": old_price,
                "promo": offer.get("description") if isinstance(offer.get("description"), str) else "",
                "in_stock": {"InStock": True, "OutOfStock": False, "SoldOut": False}.get(availability),
                "attributes": {key: product[key] for key in ("sku", "mpn", "color", "model", "additionalProperty") if key in product},
                "url": url, "method": "json_ld", "segment": segment,
            }
            address = product.get("url") or offer.get("url") or product.get("@id")
            if not isinstance(address, str) or address.startswith("#"):
                unaddressed.append(record)
                continue
            actual = urlparse(urljoin(url, address))
            if (actual.hostname and target.hostname and
                    actual.hostname.removeprefix("www.") == target.hostname.removeprefix("www.") and
                    actual.path.rstrip("/") == target.path.rstrip("/") and
                    (not target.query or not actual.query or actual.query == target.query)):
                explicit.append(record)
    if explicit:
        yield from explicit
    elif len({row["name"] for row in unaddressed}) == 1:
        yield from unaddressed


def check_url(url, host):
    parsed = urlparse(url)
    domain = parsed.hostname or ""
    if (parsed.scheme != "https" or parsed.username or parsed.password or
            parsed.port not in (None, 443) or not (domain == host or domain.endswith("." + host))):
        raise SourceError("ERR_SOURCE_CONFIG", f"Product URL must belong to {host}")
    return parsed
