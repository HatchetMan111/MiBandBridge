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
    """Mi-Fitness-Cloud: Normalisierung + Fehlerkette."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "c.db")

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_normalize_activity(self):
        from mibandbridge.cloud import normalize_activity

        out = normalize_activity({"summary": {"steps": 8123, "distance": 6100,
                                              "calories": 412, "floors": 9}},
                                 "2026-12-02", "band9")
        m = {x["metric"]: x["value"] for x in out}
        self.assertEqual(m["steps"], 8123)
        self.assertEqual(m["distance"], 6100)

    def test_normalize_sleep_minutes(self):
        from mibandbridge.cloud import normalize_sleep

        out = normalize_sleep({"summary": {"totalSleep": 420, "deepSleep": 96,
                                           "lightSleep": 214, "remSleep": 80,
                                           "awakeSleep": 30}}, "2026-12-02", "b")
        m = {x["metric"]: x["value"] for x in out}
        self.assertEqual(m["sleep_total"], 420)
        self.assertEqual(m["sleep_deep"] + m["sleep_light"] + m["sleep_rem"], 390)

    def test_missing_credentials_error_chain(self):
        from mibandbridge.cloud import CloudError, credentials

        with self.assertRaises(CloudError) as cm:
            credentials(self.store)
        msg = str(cm.exception)
        self.assertIn("user_id", msg)
        self.assertIn("pass_token", msg)   # vollstaendige Kette, nicht nur letzte Zeile

    def test_as_list_variants(self):
        from mibandbridge.cloud import _as_list

        self.assertEqual(_as_list({"data": [{"a": 1}]}), [{"a": 1}])
        self.assertEqual(_as_list({"data": {"a": 1}}), [{"a": 1}])
        self.assertEqual(_as_list([{"b": 2}]), [{"b": 2}])
        self.assertEqual(_as_list("kaputt"), [])

    def test_http_error_chain(self):
        from mibandbridge.cloud import CloudError, MiFitnessClient

        c = MiFitnessClient("1", "t", base_url="http://127.0.0.1:1")
        with self.assertRaises(CloudError) as cm:
            c.activity("2026-12-02")
        self.assertIn("Ursache", str(cm.exception))


class BleToolArgsTest(unittest.TestCase):
    """miband-ble-poll darf kein 'poll'-Unterkommando bekommen (Regression)."""

    def test_helper_called_without_poll(self):
        import inspect

        from mibandbridge import ble

        src = inspect.getsource(ble.poll_once)
        self.assertIn('startswith("miband-ble-poll")', src)


class MainWorkerWiringTest(unittest.TestCase):
    """Der Serve-Start muss die Worker mit store-Argument starten (Regression)."""

    def test_serve_starts_workers(self):
        import inspect

        from mibandbridge import __main__ as m

        src = inspect.getsource(m)
        self.assertIn("target=ble_worker, args=(store,)", src)
        self.assertIn("target=cloud_worker, args=(store,)", src)


class WorkerTest(unittest.TestCase):
    """Dauer-Worker: Fehler duerfen den Thread nicht beenden."""

    def test_cloud_worker_survives_error(self):
        import threading
        import time

        from mibandbridge import cloud

        tmp = tempfile.TemporaryDirectory()
        store = Store(Path(tmp.name) / "w.db")
        calls = {"n": 0}

        def fake_sync(store, days=2):
            calls["n"] += 1
            if calls["n"] == 1:
                raise cloud.CloudError("letzter Endpunkt tot")
            return 0

        orig = cloud.sync
        cloud.sync = fake_sync
        try:
            t = threading.Thread(target=cloud.run_forever, args=(store,),
                                 kwargs={"interval": 0.05}, daemon=True)
            t.start()
            time.sleep(0.3)
        finally:
            cloud.sync = orig
        self.assertGreaterEqual(calls["n"], 2)   # lief nach dem Fehler weiter
        rows = [r["info"] for r in store._conn.execute(
            "SELECT info FROM ingest_log WHERE source='cloud'")]
        self.assertTrue(any("letzter Endpunkt tot" in (x or "") for x in rows))
        store.close()
        tmp.cleanup()


if __name__ == "__main__":
    unittest.main(verbosity=2)