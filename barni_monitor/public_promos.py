"""Read public Telegram posts as dated observations."""
from datetime import datetime, timedelta, timezone
import re
from urllib.parse import urlparse

from .domain import CATALOG, contains, match_offer, normalized
from .network import read_url
from .sources import SourceError, TELEGRAM

PRICE = re.compile(r"(?<![\d.,])(\d{1,3}(?:[ \u00a0\u202f]\d{3})+|\d+)(?:[,.](\d{1,2}))?\s*(?:₽|руб\.?|RUB)(?!\w)", re.I)


def public_promos(channel, sku=None):
    html = read_url(f"https://t.me/s/{channel}", "t.me")
    return parse_public_promos(html, channel, sku)


def parse_public_promos(html, channel, sku=None, clock=None):
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "html.parser")
    posts = soup.select(".tgme_widget_message[data-post]")
    if not posts:
        raise SourceError("ERR_DATA_NOT_FOUND", "No public Telegram message feed")
    clock = clock or datetime.now(timezone.utc)
    catalog = [product for product in CATALOG if sku is None or sku == product["sku"]]
    for post in posts[-20:]:
        post_id = post["data-post"].split("/")
        if len(post_id) != 2 or post_id[0].casefold() != channel.casefold() or not post_id[1].isdigit():
            continue
        content = post.select_one(".tgme_widget_message_text")
        time = post.select_one("time[datetime]")
        if content is None or time is None:
            continue
        try:
            observed = datetime.fromisoformat(time["datetime"].replace("Z", "+00:00"))
        except ValueError:
            continue
        if observed.tzinfo is None or not clock - timedelta(days=14) <= observed <= clock + timedelta(minutes=5):
            continue
        for line_break in content.find_all("br"):
            line_break.replace_with("\n")
        lines = [line.strip() for line in content.get_text().splitlines() if line.strip()]
        for line in lines:
            if len(line) > 400:
                continue
            matches = list(PRICE.finditer(line))
            if len(matches) != 1:
                continue
            candidate = line[:matches[0].start()].strip(" -:—")
            evidence = normalized(candidate)
            exact = [product for product in CATALOG if contains(normalized(product["model"]), evidence)]
            if len(exact) != 1 or exact[0] not in catalog:
                continue
            product = exact[0]
            offer = {"name": candidate, "brand": None, "category": product["category"], "attributes": {}}
            if match_offer(offer, [product])[:2] != (product["sku"], "auto"):
                continue
            ident = f"{channel}/{post_id[1]}"
            yield offer | {
                "external_id": f"{ident}/{product['sku']}",
                "price": matches[0][1].replace(" ", "") + ("." + matches[0][2] if matches[0][2] else ""),
                "currency": "RUB", "promo": line, "description": "Условия и срок уточняйте в публикации.",
                "method": "telegram_public_evidence", "segment": TELEGRAM[channel],
                "url": f"https://t.me/{ident}", "observed_at": observed.astimezone(timezone.utc).isoformat(timespec="milliseconds"),
                "event_run_id": f"telegram:{ident}",
            }
