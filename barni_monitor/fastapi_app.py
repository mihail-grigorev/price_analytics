"""FastAPI and APScheduler entry point for the Compose deployment."""
import logging
import os
from contextlib import asynccontextmanager

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from .api import content_policy, dispatch
from .collect import collect, flush_outbox
from .store import migrate_sqlite, sync_clickhouse

log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_):
    migrate_sqlite(only_if_empty=True)
    if os.getenv("CLICKHOUSE_URL"):
        try:
            sync_clickhouse()
        except Exception:
            log.exception("Initial ClickHouse sync failed")
    scheduler = BackgroundScheduler(timezone="UTC")
    interval = float(os.getenv("COLLECT_INTERVAL_MINUTES", "720"))
    if interval > 0:
        scheduler.add_job(collect, "interval", minutes=interval,
                          kwargs={"scheduled": True}, max_instances=1, coalesce=True)
    if os.getenv("KAFKA_BOOTSTRAP"):
        scheduler.add_job(flush_outbox, "interval", seconds=60, max_instances=1, coalesce=True)
    scheduler.start()
    try:
        yield
    finally:
        scheduler.shutdown()


app = FastAPI(title="MerlionTech price monitor", lifespan=lifespan)


@app.get("/health")
@app.get("/")
@app.get("/app.js")
@app.get("/style.css")
@app.get("/api/catalog")
@app.get("/api/sources")
@app.get("/api/product/{sku}")
@app.get("/api/run/{run_id}")
@app.get("/api/audit")
@app.get("/api/summary")
@app.get("/api/coverage.csv")
@app.get("/api/matching-matrix.csv")
@app.get("/api/review")
@app.get("/api/review/history")
@app.post("/api/review")
@app.post("/api/collect")
@app.post("/api/own-price/{sku}")
async def route(request: Request, sku: int | None = None):
    if request.method == "POST":
        origin = request.headers.get("origin")
        if origin is not None and origin != str(request.base_url).rstrip("/"):
            return JSONResponse({"error": "Invalid origin"}, status_code=403)
    body = None
    try:
        if request.method == "POST" and (
            request.url.path == "/api/review" or request.url.path.startswith("/api/own-price/")
        ):
            body = await request.json()
        status, media, data = await run_in_threadpool(
            dispatch, request.method, request.url.path, request.url.query, body,
        )
    except (ValueError, KeyError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except Exception:
        log.exception("API request failed")
        return JSONResponse({"error": "Ошибка выполнения"}, status_code=500)
    headers = {"X-Content-Type-Options": "nosniff",
               "Content-Security-Policy": content_policy()}
    if isinstance(data, bytes):
        return Response(data, status_code=status, media_type=media, headers=headers)
    return JSONResponse(data, status_code=status, headers=headers)
