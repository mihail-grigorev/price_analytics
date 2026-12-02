"""Validation, price normalization and matching against the case workbook."""
import hashlib
import json
import re
import unicodedata
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from difflib import SequenceMatcher
from pathlib import Path

try:
    from rapidfuzz.fuzz import token_sort_ratio
except ImportError:
    def token_sort_ratio(left, right):
        return 100 * SequenceMatcher(None, " ".join(sorted(left.split())), " ".join(sorted(right.split()))).ratio()

CATALOG = json.loads(Path(__file__).with_name("catalog.json").read_text(encoding="utf-8"))
BY_SKU = {row["sku"]: row for row in CATALOG}
UNITS = re.compile(r"(\d+)\s*(тб|tb|гб|gb)(?![a-zа-я])", flags=re.I)
BRAND_ALIASES = {"bloody": "a4tech", "a4tech bloody": "a4tech"}
GUARD_SYNONYMS = {
    "черн": ("черн", "black"),
    "графит": ("графит", "graphite", "iron gray", "iron grey", "space gray", "space grey"),
    "бургунди": ("бургунди", "burgundy", "бордов"),
    "серебр": ("серебр", "silver"),
    "сер": ("сер", "gray", "grey"),
}
COLOR_CANONICAL = (
    ("бургунди", ("бургунд", "burgundy", "бордов")),
    ("графит", ("графит", "graphite", "iron gray", "iron grey", "space gray", "space grey")),
    ("чёрный", ("черн", "black")),
    ("серебристый", ("серебр", "silver")),
    ("серый", ("серый", "серая", "серое", "gray", "grey")),
    ("синий", ("синий", "синяя", "blue")),
    ("зелёный", ("зелен", "green")),
)


def utc_timestamp(value):
    """Normalize an ISO-8601 timestamp string to canonical UTC millisecond precision."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Missing observed_at timestamp")
    parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat(timespec="milliseconds")


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def dumps(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(*values):
    return hashlib.sha256(dumps(values).encode()).hexdigest()


def normalized(text):
    text = unicodedata.normalize("NFKC", str(text or "")).casefold().replace("ё", "е")
    text = re.sub(
        r"(?<!\d)(\d{3,4})\s*(?:гб|gb)\s*[/+\-\s]\s*(\d{1,2})\s*(?:гб|gb)(?!\w)",
        lambda m: f"{m[2]}/{m[1]} gb" if int(m[1]) >= 64 and int(m[2]) <= 32 else f"{m[1]} gb {m[2]} gb",
        text,
    )
    text = re.sub(r"(?<!\d)(\d{1,2})\s*(?:гб|gb)?\s*[/+]\s*(\d{2,4})\s*(гб|gb)(?!\w)", r"\1/\2 gb", text)
    text = UNITS.sub(lambda m: f"{int(m[1]) * (1024 if m[2] in ('тб', 'tb') else 1)} gb", text)
    return " ".join(re.sub(r"[^\w/]+", " ", text).split())


def contains(needle, text):
    return bool(re.search(rf"(?<!\w){re.escape(needle)}(?!\w)", text))


def brand_matches(offer_brand, name, target_brand):
    norm_offer = normalized(offer_brand)
    norm_offer = BRAND_ALIASES.get(norm_offer, norm_offer)
    if norm_offer == target_brand or contains(target_brand, name):
        return True
    return any(contains(alias, name) for alias, canonical in BRAND_ALIASES.items() if canonical == target_brand)


def guards_match(product, attributes):
    for guard in product["guards"]:
        key = normalized(guard)
        variants = GUARD_SYNONYMS.get(key, (key,))
        matched = any(
            contains(variant, attributes) if any(ch.isdigit() for ch in variant) or " " in variant
            else variant in attributes
            for variant in variants
        )
        if not matched:
            return False
    return True


def extract_normalized_specs(offer):
    """Extract canonical normalized specification fields from name, description, and attributes."""
    fields = offer.get("attributes") or {}
    text = normalized(" ".join(str(part or "") for part in (
        offer.get("name"), offer.get("description"), fields.get("color"), fields.get("colorName"),
        fields.get("capacity"), fields.get("config"), fields.get("memoryShort"), fields.get("cpu"),
        fields.get("ram"), fields.get("ssd"), json.dumps(fields.get("additionalProperty"), ensure_ascii=False),
    )))
    specs = {"normalized_name": normalized(offer.get("name"))}
    if offer.get("brand"):
        raw_brand = normalized(offer["brand"])
        specs["brand"] = BRAND_ALIASES.get(raw_brand, raw_brand)
    if mem := re.search(r"\b(\d{1,2}/\d{2,4}\s*gb)\b", text):
        specs["memory_config"] = mem.group(1)
    if storages := [int(m) for m in re.findall(r"\b(\d+)\s*gb\b", text)]:
        specs["storage_gb"] = max(storages)
        if len(storages) >= 2 and min(storages) <= 64 and max(storages) >= 128:
            specs["ram_gb"] = min(storages)
    for label, stems in COLOR_CANONICAL:
        if any(stem in text for stem in stems):
            specs["color"] = label
            break
    if dpi := re.search(r"\b(\d{3,5})\s*dpi\b", text):
        specs["dpi"] = int(dpi.group(1))
    if fields.get("cpu"):
        specs["cpu"] = str(fields["cpu"]).strip()
    if fields.get("sim_variant"):
        specs["sim"] = str(fields["sim_variant"]).strip()
    return specs


def match_offer(offer, catalog=CATALOG):
    name = normalized(offer["name"])
    fields = offer["attributes"]
    identity = normalized(" ".join(str(part or "") for part in (
        offer["name"], fields.get("model"), fields.get("mpn"), fields.get("sku"),
    )))
    attributes = normalized(" ".join(str(part or "") for part in (
        offer["name"], offer.get("description"), fields.get("color"), fields.get("colorName"),
        fields.get("capacity"), fields.get("config"), fields.get("memoryShort"), fields.get("cpu"),
        fields.get("ram"), fields.get("ssd"), json.dumps(fields.get("additionalProperty"), ensure_ascii=False),
    )))
    candidates = []
    for product in catalog:
        if offer["category"] and offer["category"] != product["category"]:
            continue
        brand = normalized(product["brand"])
        if not brand_matches(offer["brand"], name, brand):
            continue
        if any(contains(normalized(bad), identity) for bad in product.get("forbidden", ())):
            continue
        model = normalized(product["model"])
        model_parts = model.split()
        compact_model = model.replace(" ", "")
        compact_identity = identity.replace(" ", "")
        split_model_match = (
            len(model_parts) == 2
            and all(any(ch.isdigit() for ch in part) for part in model_parts)
            and all(contains(part, identity) for part in model_parts)
        )
        compact_match = (
            len(model_parts) >= 2
            and len(compact_model) >= 5
            and any(ch.isdigit() for ch in compact_model)
            and compact_model in compact_identity
        )
        if contains(model, identity) or split_model_match or compact_match:
            if guards_match(product, attributes):
                return product["sku"], "auto", "model_and_attributes", 1.0
            candidates.append((0.79, product["sku"], "missing_or_conflicting_attributes"))
            continue
        if any(contains(normalized(alias), identity) for alias in product.get("aliases", ())):
            if guards_match(product, attributes):
                candidates.append((0.83, product["sku"], "alias_and_attributes"))
                continue
        score = token_sort_ratio(normalized(f"{product['brand']} {product['model']}"), name) / 100
        if score >= 0.65:
            candidates.append((min(score, 0.84), product["sku"], "fuzzy_review"))
    if candidates:
        score, sku, method = max(candidates)
        return sku, "needs_review", method, round(score, 4)
    return None, "unmatched", "no_eligible_model", 0.0


def amount(value):
    if isinstance(value, bool):
        raise ValueError("Boolean price")
    if isinstance(value, str):
        cleaned = re.sub(r"[\s\u00a0\u202f]+", "", value)
        cleaned = re.sub(r"(?:₽|руб\.?|RUB|\$|USD|¥|CNY|€|EUR)", "", cleaned, flags=re.I)
        if re.fullmatch(r"-?\d{1,3}(?:,\d{3})+(?:\.\d+)?", cleaned):
            cleaned = cleaned.replace(",", "")
        elif "," in cleaned and "." not in cleaned:
            cleaned = cleaned.replace(",", ".")
        value = cleaned
    try:
        number = Decimal(str(value))
        if not number.is_finite() or not 0 < number < 1_000_000_000_000:
            raise ValueError("Price out of range")
        result = int((number * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
        if not result:
            raise ValueError("Price is smaller than one minor unit")
        return result
    except InvalidOperation as exc:
        raise ValueError("Invalid price") from exc


def normalize(raw, catalog=CATALOG):
    name, external_id = raw.get("name"), raw.get("external_id")
    if not isinstance(name, str) or not name.strip() or not external_id:
        raise ValueError("Missing product name or source identity")
    currency = str(raw.get("currency") or "").upper()
    if not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValueError("Invalid or missing currency")
    price = amount(raw.get("price"))
    old = amount(raw["old_price"]) if raw.get("old_price") is not None else None
    if old is not None and old < price:
        raise ValueError("Previous price is lower than current price")
    stock = raw.get("in_stock")
    if stock is not None and not isinstance(stock, bool):
        raise ValueError("Invalid stock status")
    offer = {
        "source": raw["source"], "external_id": str(external_id), "name": name.strip(),
        "brand": raw.get("brand"), "category": raw.get("category"), "currency": currency,
        "price_minor": price, "old_price_minor": old, "in_stock": stock,
        "promo": raw.get("promo") or "", "description": raw.get("description"),
        "segment": raw["segment"], "attributes": raw.get("attributes") or {},
        "url": raw["url"], "method": raw["method"],
        "observed_at": utc_timestamp(raw["observed_at"]), "run_id": raw["run_id"],
    }
    offer["normalized_specs"] = extract_normalized_specs(offer)
    sku, status, match_method, score = match_offer(offer, catalog)
    offer.update(sku=sku, status=status, match_method=match_method, confidence=score)
    offer["event_id"] = digest(offer["source"], offer["external_id"], raw.get("event_run_id") or offer["run_id"])
    offer["discount_pct"] = round(100 * (old - price) / old, 2) if old and old > price else None
    fx = raw.get("fx") or {}
    rate = Decimal(1) if currency == "RUB" else Decimal(str(fx.get("rate", "0")))
    offer["rub_minor"] = int((price * rate).quantize(Decimal(1), rounding=ROUND_HALF_UP)) if rate > 0 else None
    offer["fx_reference"] = fx.get("reference")
    return offer
