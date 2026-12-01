"""Optional allowlisted Telegram source and strictly private alert destination."""
import argparse
import asyncio
import json
import os
import sqlite3

from .collect import kafka_publisher, publish
from .domain import digest, normalize, now
from .network import ai_offers
from .sources import RUNTIME, TELEGRAM


async def listen():
    from telethon import TelegramClient, events
    from telethon.sessions import StringSession

    client = TelegramClient(StringSession(os.environ["TG_SESSION"]),
                            int(os.environ["TG_API_ID"]), os.environ["TG_API_HASH"])
    channels = {name.casefold(): (name, segment) for name, segment in TELEGRAM.items()}
    producer = kafka_publisher()

    @client.on(events.NewMessage(chats=list(TELEGRAM)))
    async def new_post(event):
        chat = await event.get_chat()
        match = channels.get((chat.username or "").casefold())
        if not match or not event.raw_text:
            return
        username, segment = match
        source = f"telegram_{username}"
        url = f"https://t.me/{username}/{event.id}"
        run_id = f"{source}:{event.id}"
        observed_at = event.date.isoformat(timespec="milliseconds")
        try:
            records = await asyncio.to_thread(ai_offers, event.raw_text, url, segment)
            if not records:
                raise ValueError("No verifiable structured price")
            for record in records:
                raw = record | {"source": source, "run_id": run_id, "observed_at": observed_at}
                offer = normalize(raw)
                await asyncio.to_thread(publish, producer, "prices.raw", offer["event_id"], raw)
        except Exception as exc:
            key = digest(run_id, "ERR_AI_UNVERIFIED")
            await asyncio.to_thread(publish, producer, "prices.dlq", key, {
                "error_id": key, "run_id": run_id, "source": source, "url": url,
                "code": getattr(exc, "code", "ERR_AI_UNVERIFIED"),
                "detail": str(exc)[:650], "observed_at": now(),
            })

    await client.connect()
    try:
        if not await client.is_user_authorized():
            raise SystemExit("TG_SESSION is not authorized")
        await client.run_until_disconnected()
    finally:
        await client.disconnect()


async def alerts():
    from aiogram import Bot
    from confluent_kafka import Consumer

    consumer = Consumer({"bootstrap.servers": os.environ["KAFKA_BOOTSTRAP"],
                         "group.id": "barni-telegram-bot", "enable.auto.commit": False,
                         "auto.offset.reset": "latest"})
    consumer.subscribe(["alerts.price_drop"])
    RUNTIME.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(RUNTIME / "alerts.db")
    db.execute("CREATE TABLE IF NOT EXISTS sent (id TEXT PRIMARY KEY)")
    try:
        async with Bot(os.environ["TG_BOT_TOKEN"]).context() as bot:
            while True:
                message = await asyncio.to_thread(consumer.poll, 1)
                if message is None:
                    continue
                if message.error():
                    raise RuntimeError(str(message.error()))
                item = json.loads(message.value())
                if not db.execute("SELECT id FROM sent WHERE id=?", (item["alert_id"],)).fetchone():
                    await bot.send_message(
                        chat_id=int(os.environ["TG_CHAT_ID"]),
                        text=f"{item['name']}\n{item['source']}: "
                             f"{item['previous_minor'] / 100:.2f} → {item['price_minor'] / 100:.2f} "
                             f"{item['currency']}\n{item['url']}",
                    )
                    db.execute("INSERT INTO sent VALUES (?)", (item["alert_id"],))
                    db.commit()
                consumer.commit(message=message, asynchronous=False)
    finally:
        db.close()
        consumer.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("role", choices=["listen", "alerts"])
    asyncio.run({"listen": listen, "alerts": alerts}[parser.parse_args().role]())
