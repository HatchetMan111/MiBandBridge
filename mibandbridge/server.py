"""HTTP-Server: React-UI + REST-API, nur Standardbibliothek."""

from __future__ import annotations

import json
import logging
import mimetypes
import subprocess
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .adapters import ingest_flat, ingest_mi_fitness
from .cloud import login_state
from .store import Store, utcnow

log = logging.getLogger("mibandbridge.server")
WEB_DIR = Path(__file__).with_name("web")
TOKEN_PLACEHOLDER = 'window.__MBB_TOKEN__=""'


def load_existing() -> dict:
    from .cloud import load_secrets

    try:
        return load_secrets()
    except Exception:  # noqa: BLE001 - secrets darf den Server nie kippen
        return {}


class Handler(BaseHTTPRequestHandler):
    server_version = "MiBandBridge/0.1"
    store: Store  # vom Server gesetzt
    token: str | None = None
    ble_interval: float = 0.0

    # ------------------------------------------------------------- Hilfszeug
    def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, obj, code: int = 200) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False, default=str).encode())

    def _auth_ok(self) -> bool:
        if not self.token:
            return True
        return self.headers.get("X-Token", "") == self.token

    MAX_BODY = 1 << 20  # 1 MiB

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n > self.MAX_BODY:
            return {}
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
            return self._file("index.html", inject_token=True)
        if u.path == "/api/health":
            return self._json({"ok": True, "version": "0.1.0"})
        rel = u.path.lstrip("/")
        if rel.startswith("assets/") or rel.endswith((".js", ".css", ".svg", ".png", ".ico")):
            return self._file(rel)  # statisch, ohne Token (die UI braucht sie)
        if not self._auth_ok():
            return self._json({"error": "auth"}, HTTPStatus.UNAUTHORIZED)
        if u.path == "/api/summary":
            day = (q.get("day") or [None])[0]
            return self._json({"ok": True, "day": day, "values": self.store.summary(day)})
        if u.path == "/api/metrics":
            return self._json(self.store.metrics())
        if u.path == "/api/devices":
            return self._json([dict(r) for r in self.store.devices()])
        if u.path == "/api/status":
            return self._json(self._status())
        if u.path == "/api/series":
            metric = (q.get("metric") or [""])[0]
            if not metric:
                return self._json({"error": "metric fehlt"}, HTTPStatus.BAD_REQUEST)
            since = (q.get("since") or [None])[0]
            limit = int((q.get("limit") or ["500"])[0])
            agg = (q.get("agg") or [""])[0]
            if agg:
                rows = self.store.series_agg(metric, since=since, agg=agg,
                                             limit=limit)
            else:
                rows = self.store.series(metric, since=since, limit=limit)
            return self._json([dict(r) for r in rows])
        if u.path == "/api/range":
            return self._json(self.store.metric_range())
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
        if u.path in ("/api/sync", "/api/sync/cloud"):
            from .sync import run_sync

            try:
                n = run_sync(self.store, force=True, mode="cloud")
            except Exception as e:  # Fehlerkette vollstaendig zurueckgeben
                log.exception("Cloud-Sync fehlgeschlagen")
                return self._json({"ok": False, "error": str(e)}, HTTPStatus.BAD_GATEWAY)
            return self._json({"ok": True, "ingested": n})
        if u.path == "/api/sync/ble":
            from .ble import poll_once

            try:
                n = poll_once(self.store)
            except Exception as e:
                log.exception("BLE-Poll fehlgeschlagen")
                return self._json({"ok": False, "error": str(e)}, HTTPStatus.BAD_GATEWAY)
            return self._json({"ok": True, "ingested": n})
        if u.path == "/api/cloud/login":
            return self._cloud_login(body)
        if u.path == "/api/cloud/code":
            return self._cloud_code(body)
        if u.path == "/api/cloud/resend":
            from .cloud import CloudAuthError, resend_code

            try:
                st = resend_code(self.store)
            except CloudAuthError as e:
                return self._json({"ok": False, "error": str(e)},
                                  HTTPStatus.BAD_GATEWAY)
            return self._json({"ok": True, "login": st})
        if u.path == "/api/cloud/logout":
            from .cloud import logout

            logout()
            return self._json({"ok": True})
        if u.path == "/api/mqtt":
            return self._mqtt_control(body)
        if u.path == "/api/secrets":
            from .cloud import CloudError, save_secrets

            data = {k: v for k, v in body.items()
                    if k in ("user_id", "pass_token", "base_url") and v}
            if not data:
                return self._json({"error": "keine Credentials geliefert"},
                                  HTTPStatus.BAD_REQUEST)
            try:
                save_secrets({**load_existing(), **data})
            except (CloudError, OSError) as e:
                return self._json({"error": str(e)}, HTTPStatus.INTERNAL_SERVER_ERROR)
            if data.get("user_id"):
                self.store.set_config("cloud_user_id", data["user_id"])
            return self._json({"ok": True})
        return self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)

    def _cloud_login(self, body: dict) -> None:
        from .cloud import CloudAuthError, start_login

        user = (body.get("username") or "").strip()
        pw = body.get("password") or ""
        if not user or not pw:
            return self._json({"ok": False, "error": "E-Mail und Passwort noetig"},
                              HTTPStatus.BAD_REQUEST)
        try:
            st = start_login(self.store, user, pw, captcha=body.get("captcha"))
        except (CloudAuthError, OSError) as e:
            log.warning("Login fehlgeschlagen: %s", e)
            return self._json({"ok": False, "error": str(e)},
                              HTTPStatus.BAD_GATEWAY)
        return self._json({"ok": True, "login": st})

    def _cloud_code(self, body: dict) -> None:
        from .cloud import CloudAuthError, submit_code

        code = (body.get("code") or "").strip()
        if not code:
            return self._json({"ok": False, "error": "Code fehlt"},
                              HTTPStatus.BAD_REQUEST)
        try:
            st = submit_code(self.store, code)
        except CloudAuthError as e:
            log.warning("2FA-Code abgelehnt: %s", e)
            return self._json({"ok": False, "error": str(e)},
                              HTTPStatus.BAD_GATEWAY)
        return self._json({"ok": True, "login": st})

    def _mqtt_control(self, body: dict) -> None:
        """MQTT konfigurieren und den Publisher-Dienst starten/stoppen."""
        action = body.get("action", "publish")
        if body.get("host") is not None:
            self.store.set_config("mqtt_host", str(body["host"]).strip())
        if body.get("port") is not None:
            self.store.set_config("mqtt_port", str(int(body["port"])))
        if body.get("prefix"):
            self.store.set_config("mqtt_prefix", str(body["prefix"]))
        if body.get("interval") is not None:
            self.store.set_config("mqtt_interval", str(float(body["interval"])))
        host = self.store.get_config("mqtt_host") or ""

        if action == "stop":
            subprocess.run(["systemctl", "disable", "--now", "mibandbridge-mqtt"],
                           capture_output=True, text=True)
            return self._json({"ok": True, "running": False})

        if not host:
            return self._json({"ok": False, "error": "kein Host gesetzt"},
                              HTTPStatus.BAD_REQUEST)

        if action == "publish":
            from .mqtt import Mqtt, publish_once

            try:
                with Mqtt(host, int(self.store.get_config("mqtt_port") or 1883)) as m:
                    n = publish_once(self.store, m,
                                     prefix=self.store.get_config("mqtt_prefix") or "miband",
                                     discovery=True)
                self.store.set_config("last_mqtt_publish", utcnow())
            except (OSError, ConnectionError) as e:
                return self._json({"ok": False, "error": f"{e.__class__.__name__}: {e}"},
                                  HTTPStatus.BAD_GATEWAY)
            return self._json({"ok": True, "published": n})

        # action == "start"
        subprocess.run(["systemctl", "enable", "mibandbridge-mqtt"],
                       capture_output=True, text=True)
        r = subprocess.run(["systemctl", "restart", "mibandbridge-mqtt"],
                           capture_output=True, text=True)
        if r.returncode != 0:
            return self._json({"ok": False,
                               "error": (r.stderr or r.stdout).strip()[:400]},
                              HTTPStatus.BAD_GATEWAY)
        return self._json({"ok": True, "running": True})

    # ------------------------------------------------------------------ Status
    def _status(self) -> dict:
        import shutil

        try:
            secrets = load_existing()
        except Exception:  # noqa: BLE001
            secrets = {}
        ble_tool = self.store.get_config("ble_tool") or "miband-ble-poll"
        log_rows = self.store.recent_log(20)
        return {
            "mode": self.store.get_config("sync_mode") or "cloud",
            "mqtt": self._mqtt_status(),
            "ble_interval": self.ble_interval,
            "ble_tool": ble_tool if shutil.which(ble_tool) else None,
            "ble_ready": bool(shutil.which(ble_tool)),
            "ble_last": self.store.get_config("last_ble_poll"),
            "cloud_ready": bool(secrets.get("user_id")
                                and (secrets.get("service_token") or secrets.get("pass_token"))),
            "cloud_last": self.store.get_config("last_cloud_sync"),
            "cloud_region": secrets.get("region") or self.store.get_config("cloud_region") or "de",
            "cloud_login": login_state(),
            "cloud_has_password": False,
            "secrets": {"user_id": secrets.get("user_id", "")},
            "log": log_rows,
        }

    def _mqtt_status(self) -> dict:
        host = self.store.get_config("mqtt_host") or ""
        active, enabled = False, False
        if host:
            for args, key in ((["is-active"], "a"), (["is-enabled"], "e")):
                r = subprocess.run(["systemctl", *args, "mibandbridge-mqtt"],
                                   capture_output=True, text=True)
                if key == "a":
                    active = r.returncode == 0
                else:
                    enabled = r.returncode == 0
        return {
            "host": host,
            "port": int(self.store.get_config("mqtt_port") or 1883),
            "prefix": self.store.get_config("mqtt_prefix") or "miband",
            "interval": float(self.store.get_config("mqtt_interval") or 300),
            "active": active,
            "enabled": enabled,
            "last_publish": self.store.get_config("last_mqtt_publish"),
        }

    def _file(self, name: str, *, inject_token: bool = False):
        root = WEB_DIR.resolve()
        p = (root / name).resolve()
        try:
            p.relative_to(root)          # blockt ../ und Symlink-Ausbruch
        except ValueError:
            return self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)
        if not p.is_file():
            return self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        data = p.read_bytes()
        if inject_token and self.token:
            data = data.replace(TOKEN_PLACEHOLDER.encode(),
                                f'window.__MBB_TOKEN__="{self.token}"'.encode())
        self._send(200, data, ctype)


def serve(host: str, port: int, store: Store, token: str | None = None,
          ble_interval: float = 0.0) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,),
                   {"store": store, "token": token, "ble_interval": ble_interval})
    httpd = ThreadingHTTPServer((host, port), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    log.info("HTTP auf http://%s:%d", host, port)
    return httpd