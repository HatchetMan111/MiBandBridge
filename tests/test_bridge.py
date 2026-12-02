#!/usr/bin/env python3
"""Unit-Tests:ierbar ohne externe Pakete (nur stdlib unittest)."""

import json
import os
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


if __name__ == "__main__":
    unittest.main(verbosity=2)