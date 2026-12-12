"""Main Street web page: pick a business and a Triangle town, watch Tavily + Claude work.

    .venv/bin/python server.py      # then open http://127.0.0.1:8000

Standard library only. GET /api/run streams progress as server-sent events,
then one "result" event with the checklist.
"""

from __future__ import annotations

import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from dotenv import find_dotenv, load_dotenv

sys.path.insert(0, str(Path(__file__).parent))
from launch import TOWNS, run  # noqa: E402

PAGE = Path(__file__).parent / "index.html"
PORT = int(os.getenv("PORT", "8000"))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # quieter console
        sys.stderr.write(f"  {self.command} {self.path.split('?')[0]}\n")

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/":
            body = PAGE.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif url.path == "/api/towns":
            self._json({"towns": [t["name"] for t in TOWNS.values()]})
        elif url.path == "/api/run":
            self._run(parse_qs(url.query))
        else:
            self.send_error(404)

    def _json(self, data):
        body = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _run(self, q):
        business = (q.get("business", [""])[0]).strip()[:80]
        town = TOWNS.get((q.get("town", [""])[0]).strip().lower())

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()

        def send(event: str, data) -> None:
            self.wfile.write(f"event: {event}\ndata: {json.dumps(data)}\n\n".encode())
            self.wfile.flush()

        try:
            if not business or not town:
                raise RuntimeError("Pick a business type and a town.")
            result = run(business, town, log=lambda kind, text: send("step", {"kind": kind, "text": text}))
            send("result", result)
        except (BrokenPipeError, ConnectionResetError):
            return  # browser closed the page
        except Exception as exc:  # show any failure on the page, keep serving
            try:
                send("failure", {"message": str(exc)})
            except (BrokenPipeError, ConnectionResetError):
                pass


def main() -> None:
    load_dotenv(find_dotenv())
    if not os.getenv("TAVILY_API_KEY"):
        sys.exit("TAVILY_API_KEY is missing from .env")
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"Main Street running at http://127.0.0.1:{PORT}  (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
