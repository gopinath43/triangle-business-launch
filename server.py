"""Main Street web app: pick a business and a Triangle town, watch Tavily + Claude work.

    .venv/bin/python server.py      # then open http://127.0.0.1:8000

Standard library only. GET /api/run streams progress as server-sent events,
then one "result" event with the checklist.

Production behaviour (all tunable with environment variables):
- CACHE_HOURS (12): the same business + town is served from cache, instantly and free.
- RUNS_PER_HOUR (6): fresh runs allowed per visitor IP per hour.
- MAX_CONCURRENT (3): fresh runs at the same time; more get a "busy" message.
- HOST / PORT: bind address; HOST defaults to 0.0.0.0 when the platform sets PORT.
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from collections import defaultdict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from dotenv import find_dotenv, load_dotenv

sys.path.insert(0, str(Path(__file__).parent))
from launch import TOWNS, run  # noqa: E402

PAGE = Path(__file__).parent / "index.html"
CACHE_DIR = Path(__file__).parent / "out"
PORT = int(os.getenv("PORT", "8000"))
HOST = os.getenv("HOST", "0.0.0.0" if "PORT" in os.environ else "127.0.0.1")
CACHE_HOURS = float(os.getenv("CACHE_HOURS", "12"))
RUNS_PER_HOUR = int(os.getenv("RUNS_PER_HOUR", "6"))
MAX_CONCURRENT = int(os.getenv("MAX_CONCURRENT", "3"))

BUSINESS_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 &'/,.-]{1,59}$")
slots = threading.BoundedSemaphore(MAX_CONCURRENT)
recent_runs: dict[str, deque] = defaultdict(deque)
rate_lock = threading.Lock()


def cache_path(business: str, town: dict) -> Path:
    slug = re.sub(r"[^a-z0-9]+", "-", f"{business}-{town['name']}".lower()).strip("-")
    return CACHE_DIR / f"{slug}.json"


def allow_run(ip: str) -> bool:
    now = time.time()
    with rate_lock:
        q = recent_runs[ip]
        while q and now - q[0] > 3600:
            q.popleft()
        if len(q) >= RUNS_PER_HOUR:
            return False
        q.append(now)
        return True


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stderr.write(f"{time.strftime('%H:%M:%S')} {self.command} {self.path.split('?')[0]} {args[1] if len(args) > 1 else ''}\n")

    def client_ip(self) -> str:
        fwd = self.headers.get("X-Forwarded-For", "")
        return fwd.split(",")[0].strip() or self.client_address[0]

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/":
            self._send(200, "text/html; charset=utf-8", PAGE.read_bytes())
        elif url.path == "/healthz":
            self._send(200, "text/plain", b"ok")
        elif url.path == "/api/towns":
            self._send(200, "application/json", json.dumps({"towns": [t["name"] for t in TOWNS.values()]}).encode())
        elif url.path == "/api/run":
            self._run(parse_qs(url.query))
        else:
            self._send(404, "text/plain", b"not found")

    def _send(self, code: int, ctype: str, body: bytes):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _run(self, q):
        business = re.sub(r"\s+", " ", q.get("business", [""])[0]).strip()
        town = TOWNS.get(q.get("town", [""])[0].strip().lower())

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

        write_lock = threading.Lock()

        def send(event: str, data) -> None:
            with write_lock:
                self.wfile.write(f"event: {event}\ndata: {json.dumps(data)}\n\n".encode())
                self.wfile.flush()

        def fail(message: str) -> None:
            try:
                send("failure", {"message": message})
            except (BrokenPipeError, ConnectionResetError):
                pass

        if not town:
            return fail("Pick one of the towns in the list.")
        if not BUSINESS_OK.match(business):
            return fail("Describe the business in 2 to 60 letters, like \"food truck\" or \"hair salon\".")

        cached = cache_path(business, town)
        if cached.exists() and time.time() - cached.stat().st_mtime < CACHE_HOURS * 3600:
            result = json.loads(cached.read_text())
            result["cached_at"] = time.strftime("%Y-%m-%d %H:%M", time.localtime(cached.stat().st_mtime))
            send("step", {"kind": "cache", "text": f"checked recently ({result['cached_at']}), showing that result"})
            return send("result", result)

        if not allow_run(self.client_ip()):
            return fail(f"You've built {RUNS_PER_HOUR} new checklists this hour. Try again later; "
                        "checklists someone already built still load instantly.")
        if not slots.acquire(blocking=False):
            return fail("A few checklists are being built right now. Please try again in a minute.")

        done = threading.Event()

        def heartbeat():  # keeps proxies from closing a quiet stream during the Claude step
            while not done.wait(15):
                try:
                    with write_lock:
                        self.wfile.write(b": keep-alive\n\n")
                        self.wfile.flush()
                except OSError:
                    return

        threading.Thread(target=heartbeat, daemon=True).start()
        try:
            result = run(business, town, log=lambda kind, text: send("step", {"kind": kind, "text": text}))
            CACHE_DIR.mkdir(exist_ok=True)
            cached.write_text(json.dumps(result))
            send("result", result)
        except (BrokenPipeError, ConnectionResetError):
            pass  # visitor closed the page
        except Exception as exc:
            sys.stderr.write(f"run failed: {exc!r}\n")
            fail("Something went wrong building this checklist. Please try again.")
        finally:
            done.set()
            slots.release()


def seed_examples() -> None:
    """Copy bundled example results into the cache so the "Try" links load instantly."""
    CACHE_DIR.mkdir(exist_ok=True)
    for src in (Path(__file__).parent / "examples" / "cache").glob("*.json"):
        dst = CACHE_DIR / src.name
        if not dst.exists():
            dst.write_bytes(src.read_bytes())


def main() -> None:
    load_dotenv(find_dotenv(usecwd=True))
    seed_examples()
    if not os.getenv("TAVILY_API_KEY"):
        sys.exit("TAVILY_API_KEY is missing (set it in .env or the host's environment)")
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    server.daemon_threads = True
    print(f"Main Street running at http://{HOST}:{PORT}  (Ctrl+C to stop)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
