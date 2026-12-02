"""CLI and zero-dependency demo HTTP server."""
import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from .api import content_policy, dispatch
from .collect import collect, flush_outbox
from .domain import dumps
from .sources import import_case
from .store import migrate_sqlite, sync_clickhouse


class Handler(BaseHTTPRequestHandler):
    def handle_request(self):
        target = urlsplit(self.path)
        try:
            if self.command == "POST" and self.headers.get("Origin") not in (
                None, f"http://{self.headers.get('Host')}",
            ):
                self.send_error(403)
                return
            size = int(self.headers.get("Content-Length", 0))
            if not 0 <= size <= 32_000:
                self.send_error(413)
                return
            body = json.loads(self.rfile.read(size)) if size else None
            status, media, result = dispatch(self.command, target.path, target.query, body)
        except (ValueError, KeyError) as exc:
            status, media, result = 400, "", {"error": str(exc)}
        except Exception:
            import traceback
            traceback.print_exc()
            status, media, result = 500, "", {"error": "Внутренняя ошибка сервера"}
        data = result if isinstance(result, bytes) else dumps(result).encode()
        self.send_response(status)
        self.send_header("Content-Type", media or "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", content_policy())
        self.end_headers()
        self.wfile.write(data)

    do_GET = handle_request
    do_POST = handle_request


def periodic(interval, stop):
    while not stop.wait(interval):
        try:
            print(dumps(collect(scheduled=True)), flush=True)
        except Exception as exc:
            print(f"Scheduled run failed: {exc}", flush=True)


def main():
    parser = argparse.ArgumentParser(description="Стенд мониторинга MerlionTech")
    actions = parser.add_subparsers(dest="action", required=True)
    importer = actions.add_parser("import-case")
    importer.add_argument("archive")
    job = actions.add_parser("collect")
    job.add_argument("--source", action="append")
    job.add_argument("--sku", type=int)
    job.add_argument("--run-id")
    actions.add_parser("flush")
    migrator = actions.add_parser("migrate-sqlite")
    migrator.add_argument("--path")
    actions.add_parser("sync-clickhouse")
    server = actions.add_parser("serve")
    server.add_argument("--port", type=int, default=8080)
    server.add_argument("--interval-minutes", type=float, default=0)
    args = parser.parse_args()
    if args.action == "import-case":
        import_case(args.archive)
    elif args.action == "collect":
        result = collect(args.source, args.sku, args.run_id)
        print(dumps(result))
        return 1 if result["status"] in {"failed", "partial"} else 0
    elif args.action == "flush":
        status = flush_outbox()
        print(status)
        return int(status == "pending")
    elif args.action == "migrate-sqlite":
        print(dumps(migrate_sqlite(args.path)))
        return 0
    elif args.action == "sync-clickhouse":
        print(dumps(sync_clickhouse()))
        return 0
    else:
        from threading import Event
        stop = Event()
        with ThreadPoolExecutor(max_workers=1) as pool, ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as http:
            if args.interval_minutes > 0:
                pool.submit(periodic, args.interval_minutes * 60, stop)
            print(f"http://127.0.0.1:{args.port}", flush=True)
            try:
                http.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                stop.set()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
