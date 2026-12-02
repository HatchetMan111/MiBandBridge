"""Winziger HTTP-Server: REST-API + Web-UI, nur Standardbibliothek."""

from __future__ import annotations

import json
import logging
import mimetypes
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .adapters import ingest_flat, ingest_mi_fitness
from .store import Store

log = logging.getLogger("mibandbridge.server")
WEB_DIR = Path(__file__).with_name("web")


class Handler(BaseHTTPRequestHandler):
    server_version = "MiBandBridge/0.1"
    store: Store  # vom Server gesetzt
    token: str | None = None

    # ------------------------------------------------------------- Hilfszeug
    def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200, qs: dict | None = None) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False, default=str).encode())

    def _auth_ok(self) -> bool:
        if not self.token:
            return True
        return self.headers.get("X-Token", "") == self.token

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode())
        except json.JSONDecodeError:
            return {}

    def log_message(self, fmt, *args):  # leiser als Default
        log.debug("%s - %s", self.address_string(), fmt % args)

    # ------------------------------------------------------------------ Routen
    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path in ("/", "/index.html"):
            return self._file("index.html")
        if u.path == "/api/health":
            return self._json({"ok": True, "version": "0.1.0"})
        if not self._auth_ok():
            return self._json({"error": "auth"}, HTTPStatus.UNAUTHORIZED)
        if u.path == "/api/summary":
            day = (q.get("day") or [None])[0]
            return self._json({"ok": True, "day": day, "values": self.store.summary(day)})
        if u.path == "/api/metrics":
            return self._json(self.store.metrics())
        if u.path == "/api/devices":
            return self._json([dict(r) for r in self.store.devices()])
        if u.path == "/api/series":
            metric = (q.get("metric") or [""])[0]
            if not metric:
                return self._json({"error": "metric fehlt"}, HTTPStatus.BAD_REQUEST)
            rows = self.store.series(metric, since=(q.get("since") or [None])[0],
                                     limit=int((q.get("limit") or ["500"])[0]))
            return self._json([dict(r) for r in rows])
        if u.path == "/api/last":
            metric = (q.get("metric") or [""])[0]
            row = self.store.latest(metric)
            return self._json(dict(row) if row else None)
        return self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)

    def do_POST(self):
        u = urlparse(self.path)
        if not self._auth_ok():
            return self._json({"error": "auth"}, HTTPStatus.UNAUTHORIZED)
        body = self._body()
        if u.path == "/api/ingest":
            device = body.get("device")
            if "samples" in body:
                n = ingest_mi_fitness(self.store, body, device)
            else:
                n = ingest_flat(self.store, body, "manual", device)
            return self._json({"ok": True, "ingested": n})
        if u.path == "/api/ingest/ha":
            from .adapters import ha_states

            n = ha_states(self.store, body.get("base_url", ""), body.get("token", ""),
                          body.get("prefix", "miband_"))
            return self._json({"ok": True, "ingested": n})
        if u.path == "/api/sync":
            from .sync import run_sync

            n = run_sync(self.store, force=True)
            return self._json({"ok": True, "ingested": n})
        return self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)

    def _file(self, name: str):
        p = WEB_DIR / name
        if not p.is_file():
            return self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype == "application/javascript":
            ctype += "; charset=utf-8"
        self._send(200, p.read_bytes(), ctype)


def serve(host: str, port: int, store: Store, token: str | None = None) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"store": store, "token": token})
    httpd = ThreadingHTTPServer((host, port), handler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    log.info("HTTP auf http://%s:%d", host, port)
    return httpd