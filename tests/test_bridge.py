#!/usr/bin/env python3
"""Unit-Tests:ierbar ohne externe Pakete (nur stdlib unittest)."""

import json
import os
import socket
import sys
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mibandbridge.adapters import ingest_flat, ingest_mi_fitness
from mibandbridge.server import serve
from mibandbridge.store import Store, normalize_ts

SAMPLE = {
    "device": "AA:BB:CC:DD:EE:FF",
    "model": "Xiaomi Smart Band 9",
    "battery": 74,
    "samples": [
        {"metric": "steps", "value": 8123, "ts": "2026-12-02T08:00:00Z"},
        {"metric": "heart_rate", "value": 62, "ts": "2026-12-02T08:05:00Z"},
        {"metric": "sleep_deep", "value": 96, "ts": "2026-12-02T06:00:00Z"},
        {"metric": "sleep_light", "value": 214, "ts": "2026-12-02T06:00:00Z"},
        {"metric": "weight", "value": "78,4", "ts": "2026-12-02T07:00:00Z"},
    ],
}


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "t.db")

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_ingest_and_summary(self):
        n = ingest_mi_fitness(self.store, SAMPLE)
        self.assertEqual(n, 6)  # 5 Samples + Akku
        s = self.store.summary("2026-12-02")
        self.assertEqual(s["steps"], 8123)
        self.assertEqual(s["sleep_deep"] + s["sleep_light"], 310)
        self.assertAlmostEqual(s["weight"], 78.4, places=2)
        self.assertEqual(s["battery"], 74)
        devs = self.store.devices()
        self.assertEqual(devs[0]["device"], "AA:BB:CC:DD:EE:FF")
        self.assertEqual(devs[0]["model"], "Xiaomi Smart Band 9")

    def test_idempotent(self):
        ingest_mi_fitness(self.store, SAMPLE)
        ingest_mi_fitness(self.store, SAMPLE)
        self.assertEqual(len(self.store.series("steps")), 1)

    def test_flat_and_text(self):
        ingest_flat(self.store, {"steps": 5, "state": "tief", "battery": 50}, "mqtt", "band9")
        self.assertEqual(self.store.latest("steps")["value"], 5)
        self.assertEqual(self.store.latest("state")["text_value"], "tief")

    def test_normalize_ts(self):
        self.assertTrue(normalize_ts(1764684000).startswith("2025-12-02T"))
        self.assertTrue(normalize_ts(1764684000000).startswith("2025-12-02T"))
        self.assertTrue(normalize_ts("2026-12-02T08:00:00Z").startswith("2026-12-02T08:00:00"))


class HttpTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._saved = os.environ.get("MIBANDBRIDGE_TOKEN")
        cls.tmp = tempfile.TemporaryDirectory()
        cls.store = Store(Path(cls.tmp.name) / "h.db")
        os.environ.pop("MIBANDBRIDGE_TOKEN", None)
        cls.httpd = serve("127.0.0.1", 0, cls.store, token="secret")
        cls.port = cls.httpd.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.store.close()
        if cls._saved is not None:
            os.environ["MIBANDBRIDGE_TOKEN"] = cls._saved
        cls.tmp.cleanup()

    def _get(self, path, token=None):
        req = urllib.request.Request(self.base + path)
        if token:
            req.add_header("X-Token", token)
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read())

    def setUp(self):
        # frische DB je Test, sonst rechnen die additiven Metriken hoch
        self.store._conn.executescript("DELETE FROM samples; DELETE FROM devices; DELETE FROM ingest_log;")
        ingest_mi_fitness(self.store, SAMPLE)

    def test_health(self):
        self.assertTrue(self._get("/api/health")["ok"])

    def test_summary_requires_token(self):
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self._get("/api/summary")
        self.assertEqual(cm.exception.code, 401)
        self.assertEqual(self._get("/api/summary?day=2026-12-02", "secret")["values"]["steps"], 8123)

    def test_ingest_requires_token(self):
        req = urllib.request.Request(self.base + "/api/ingest", method="POST",
                                     data=b'{"steps":1}',
                                     headers={"Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(cm.exception.code, 401)

    def test_ingest(self):
        req = urllib.request.Request(self.base + "/api/ingest", method="POST",
                                     data=json.dumps({"device": "x", "steps": 3}).encode(),
                                     headers={"Content-Type": "application/json", "X-Token": "secret"})
        with urllib.request.urlopen(req, timeout=5) as r:
            self.assertEqual(json.loads(r.read())["ingested"], 1)

    def test_index(self):
        with urllib.request.urlopen(self.base + "/", timeout=5) as r:
            self.assertIn(b"MiBandBridge", r.read())


class RedirectTest(unittest.TestCase):
    """Die 2FA-Kette braucht den Location-Header: 302 darf nicht gefolgt werden."""

    @classmethod
    def setUpClass(cls):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path.startswith("/a"):
                    self.send_response(302)
                    self.send_header("Location", "/b")
                    self.end_headers()
                else:
                    body = b'{"ok": true}'
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

            def log_message(self, *a):
                pass

        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def test_follow_false_keeps_location(self):
        from mibandbridge.mifitness import Http, _location

        h = Http(timeout=5)
        r = h.request("GET", f"http://127.0.0.1:{self.port}/a", follow=False)
        self.assertEqual(r.status, 302)
        self.assertEqual(_location(r), f"http://127.0.0.1:{self.port}/b")

    def test_follow_true_reaches_body(self):
        from mibandbridge.mifitness import Http

        h = Http(timeout=5)
        r = h.request("GET", f"http://127.0.0.1:{self.port}/a")
        self.assertEqual(r.status, 200)
        self.assertIn("ok", r.text)


class MqttTest(unittest.TestCase):
    """MQTT-Publisher gegen einen Fake-Broker (Nachbau von MQTT 3.1.1)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "m.db")
        ingest_mi_fitness(self.store, SAMPLE)
        self.srv = socket.socket()
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(1)
        self.port = self.srv.getsockname()[1]
        self.received: list[tuple[str, str]] = []
        self.t = threading.Thread(target=self._serve, daemon=True)
        self.t.start()

    def tearDown(self):
        self.srv.close()
        self.store.close()
        self.tmp.cleanup()

    def _serve(self):
        try:
            self.srv.settimeout(5)
            conn, _ = self.srv.accept()
        except OSError:
            return
        with conn:
            conn.settimeout(5)
            conn.recv(4096)                       # CONNECT
            conn.sendall(bytes([0x20, 0x02, 0, 0]))  # CONNACK
            buf = b""
            while True:
                try:
                    d = conn.recv(65535)
                except OSError:
                    break
                if not d:
                    break
                buf += d
                while len(buf) >= 2:
                    b0 = buf[0]
                    mult, ln, i = 1, 0, 1
                    while True:
                        if i >= len(buf):
                            ln = None
                            break
                        eb = buf[i]; i += 1
                        ln += (eb & 127) * mult
                        mult *= 128
                        if not eb & 0x80:
                            break
                    if ln is None or len(buf) < i + ln:
                        break
                    body = buf[i:i + ln]; buf = buf[i + ln:]
                    if b0 >> 4 == 3:
                        tl = (body[0] << 8) | body[1]
                        self.received.append((body[2:2 + tl].decode(),
                                              body[2 + tl:].decode()))
                    elif b0 >> 4 == 14:
                        conn.sendall(bytes([0xD0, 0x00]))

    def test_publish_with_discovery(self):
        from mibandbridge.mqtt import Mqtt, publish_once

        with Mqtt("127.0.0.1", self.port, client_id="test") as m:
            n = publish_once(self.store, m, prefix="miband", discovery=True)
        self.t.join(timeout=3)
        topics = dict(self.received)
        # 6 Metriken (5 Samples + Akku) + 6 Discovery-Configs
        self.assertEqual(n, 12)
        self.assertEqual(topics["miband/steps/state"], "8123.0")
        self.assertIn("homeassistant/sensor/miband_steps/config", topics)
        self.assertIn('"state_class": "total_increasing"', topics["homeassistant/sensor/miband_steps/config"])


class BlePollTest(unittest.TestCase):
    def test_normalize(self):
        import importlib.machinery
        import importlib.util

        path = Path(__file__).resolve().parents[1] / "bin" / "miband-ble-poll"
        loader = importlib.machinery.SourceFileLoader("poll", str(path))
        spec = importlib.util.spec_from_loader("poll", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        out = mod.normalize({"device": "AA", "battery": 74,
                             "samples": [{"metric": "steps", "value": 5},
                                         {"metric": "unbekannt", "value": 1}]})
        self.assertEqual(out["device"], "AA")
        metrics = [x["metric"] for x in out["samples"]]
        self.assertEqual(metrics, ["steps", "battery"])  # unbekannt verworfen


class CloudTest(unittest.TestCase):
    """Mi-Fitness-Cloud: Normalisierung, Signatur, Fehlerkette."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "c.db")
        self._old = os.environ.get("MBB_SECRETS")
        os.environ["MBB_SECRETS"] = str(Path(self.tmp.name) / "secrets.json")

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()
        if self._old is not None:
            os.environ["MBB_SECRETS"] = self._old
        else:
            os.environ.pop("MBB_SECRETS", None)

    # -- Normalisierung ------------------------------------------------
    def test_normalize_items_metrics(self):
        from mibandbridge.mifitness import normalize_items

        items = [
            {"key": "heart_rate", "time": 1764680000, "value": '{"bpm": 62}'},
            {"key": "resting_heart_rate", "time": 1764680000, "value": '{"bpm": 55}'},
            {"key": "weight", "time": 1764680000, "value": '{"weight": 78.4}'},
            {"key": "spo2", "time": 1764680000, "value": '{"spo2": 97}'},
        ]
        out = {x["metric"]: x["value"] for x in normalize_items(items)}
        self.assertEqual(out["heart_rate"], 62)
        self.assertEqual(out["resting_heart_rate"], 55)
        self.assertAlmostEqual(out["weight"], 78.4)
        self.assertEqual(out["spo2"], 97)

    def test_normalize_sleep(self):
        from mibandbridge.mifitness import normalize_items

        items = [{"key": "sleep", "time": 1764680000, "value": json.dumps({
            "bedtime": 1764640000, "wake_up_time": 1764665200,
            "duration": 420, "sleep_deep_duration": 96,
            "sleep_light_duration": 214, "sleep_rem_duration": 80,
            "avg_hr": 54, "awake_count": 3})}]
        out = {x["metric"]: x["value"] for x in normalize_items(items)}
        self.assertEqual(out["sleep_total"], 420)
        self.assertEqual(out["sleep_deep"] + out["sleep_light"] + out["sleep_rem"], 390)

    def test_steps_deduplicated_by_day(self):
        from mibandbridge.mifitness import normalize_items

        # gleicher Block zweimal (Server schickt ihn erneut) -> nicht addieren
        items = [
            {"key": "steps", "time": 1764640000, "value": '{"steps": 500, "distance": 400}'},
            {"key": "steps", "time": 1764640000, "value": '{"steps": 500, "distance": 400}'},
            {"key": "steps", "time": 1764643600, "value": '{"steps": 700, "distance": 560}'},
        ]
        out = {x["metric"]: x["value"] for x in normalize_items(items)}
        self.assertEqual(out["steps"], 1200)   # 500 + 700, nicht 1700

    # -- Signatur ------------------------------------------------------
    def test_rc4_known_vector(self):
        from mibandbridge.mifitness import rc4

        self.assertEqual(rc4(b"Key", b"Plaintext", skip=0).hex(),
                         "bbf316e8d940af0ad3")

    def test_signed_params_shape(self):
        import base64 as b64

        from mibandbridge.mifitness import build_get_params

        p, snonce = build_get_params(
            "https://de.hlth.io.mi.com/app/v1/data/get_fitness_data_by_watermark",
            {"userid": "1", "limit": 50, "watermark": 0},
            b64.b64encode(b"y" * 16).decode())
        self.assertEqual(sorted(p), ["_nonce", "data", "rc4_hash__",
                                     "signature", "ssecurity"])
        self.assertIn("signature", p)
        self.assertIn("rc4_hash__", p)
        self.assertTrue(snonce)

    # -- Fehlerkette ---------------------------------------------------
    def test_missing_credentials_error_chain(self):
        from mibandbridge.cloud import CloudAuthError, credentials

        with self.assertRaises(CloudAuthError) as cm:
            credentials(self.store)
        msg = str(cm.exception)
        self.assertIn("Konto", msg)
        self.assertIn("Anmelden", msg)   # Hinweis auf den Weg, nicht nur letzte Zeile

    def test_http_error_chain(self):
        from mibandbridge.mifitness import CloudAuthError, Http

        with self.assertRaises(CloudAuthError) as cm:
            Http(timeout=2).request("GET", "http://127.0.0.1:1/x")
        self.assertIn("Ursache", str(cm.exception))

    def test_login_state_machine(self):
        from mibandbridge.cloud import login_state

        st = login_state()
        self.assertIn("stage", st)
        self.assertFalse(st["needs_code"])


class RedirectTest(unittest.TestCase):
    """Die 2FA-Kette braucht den Location-Header: 302 darf nicht gefolgt werden."""

    @classmethod
    def setUpClass(cls):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path.startswith("/a"):
                    self.send_response(302)
                    self.send_header("Location", "/b")
                    self.end_headers()
                else:
                    body = b'{"ok": true}'
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

            def log_message(self, *a):
                pass

        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def test_follow_false_keeps_location(self):
        from mibandbridge.mifitness import Http, _location

        h = Http(timeout=5)
        r = h.request("GET", f"http://127.0.0.1:{self.port}/a", follow=False)
        self.assertEqual(r.status, 302)
        self.assertEqual(_location(r), f"http://127.0.0.1:{self.port}/b")

    def test_follow_true_reaches_body(self):
        from mibandbridge.mifitness import Http

        h = Http(timeout=5)
        r = h.request("GET", f"http://127.0.0.1:{self.port}/a")
        self.assertEqual(r.status, 200)
        self.assertIn("ok", r.text)


class MqttTest(unittest.TestCase):
    """MQTT-Publisher gegen einen Fake-Broker (Nachbau von MQTT 3.1.1)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "m.db")
        ingest_mi_fitness(self.store, SAMPLE)
        self.srv = socket.socket()
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(1)
        self.port = self.srv.getsockname()[1]
        self.received: list[tuple[str, str]] = []
        self.t = threading.Thread(target=self._serve, daemon=True)
        self.t.start()

    def tearDown(self):
        self.srv.close()
        self.store.close()
        self.tmp.cleanup()

    def _serve(self):
        try:
            self.srv.settimeout(5)
            conn, _ = self.srv.accept()
        except OSError:
            return
        with conn:
            conn.settimeout(5)
            conn.recv(4096)                       # CONNECT
            conn.sendall(bytes([0x20, 0x02, 0, 0]))  # CONNACK
            buf = b""
            while True:
                try:
                    d = conn.recv(65535)
                except OSError:
                    break
                if not d:
                    break
                buf += d
                while len(buf) >= 2:
                    b0 = buf[0]
                    mult, ln, i = 1, 0, 1
                    while True:
                        if i >= len(buf):
                            ln = None
                            break
                        eb = buf[i]; i += 1
                        ln += (eb & 127) * mult
                        mult *= 128
                        if not eb & 0x80:
                            break
                    if ln is None or len(buf) < i + ln:
                        break
                    body = buf[i:i + ln]; buf = buf[i + ln:]
                    if b0 >> 4 == 3:
                        tl = (body[0] << 8) | body[1]
                        self.received.append((body[2:2 + tl].decode(),
                                              body[2 + tl:].decode()))
                    elif b0 >> 4 == 14:
                        conn.sendall(bytes([0xD0, 0x00]))

    def test_publish_with_discovery(self):
        from mibandbridge.mqtt import Mqtt, publish_once

        with Mqtt("127.0.0.1", self.port, client_id="test") as m:
            n = publish_once(self.store, m, prefix="miband", discovery=True)
        self.t.join(timeout=3)
        topics = dict(self.received)
        # 6 Metriken (5 Samples + Akku) + 6 Discovery-Configs
        self.assertEqual(n, 12)
        self.assertEqual(topics["miband/steps/state"], "8123.0")
        self.assertIn("homeassistant/sensor/miband_steps/config", topics)
        self.assertIn('"state_class": "total_increasing"', topics["homeassistant/sensor/miband_steps/config"])


class BlePollTest(unittest.TestCase):
    def test_normalize(self):
        import importlib.machinery
        import importlib.util

        path = Path(__file__).resolve().parents[1] / "bin" / "miband-ble-poll"
        loader = importlib.machinery.SourceFileLoader("poll", str(path))
        spec = importlib.util.spec_from_loader("poll", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        out = mod.normalize({"device": "AA", "battery": 74,
                             "samples": [{"metric": "steps", "value": 5},
                                         {"metric": "unbekannt", "value": 1}]})
        self.assertEqual(out["device"], "AA")
        metrics = [x["metric"] for x in out["samples"]]
        self.assertEqual(metrics, ["steps", "battery"])  # unbekannt verworfen


if __name__ == "__main__":
    unittest.main(verbosity=2)