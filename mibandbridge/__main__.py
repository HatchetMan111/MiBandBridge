#!/usr/bin/env python3
"""MiBandBridge - CLI.

    mibandbridge serve [--port 8790] [--token T]
    mibandbridge sync  [--force]
    mibandbridge import <datei.json>
    mibandbridge ha    --url http://ha:8123 --token ... [--prefix miband_]
    mibandbridge summary [--day YYYY-MM-DD]
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mibandbridge import __version__
from mibandbridge.adapters import ha_publish, ha_states, ingest_flat, ingest_mi_fitness
from mibandbridge.server import serve
from mibandbridge.store import Store
from mibandbridge.sync import run_sync

DEFAULT_DB = os.environ.get("MIBANDBRIDGE_DB", "/var/lib/mibandbridge/mibandbridge.db")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="mibandbridge", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--db", default=DEFAULT_DB)
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", help="Web-UI + REST-API starten")
    s.add_argument("--host", default="0.0.0.0")
    s.add_argument("--port", type=int, default=8790)
    s.add_argument("--token", default=os.environ.get("MIBANDBRIDGE_TOKEN"))
    s.add_argument("--ble-interval", type=float, default=0.0,
                   help="BLE-Poll alle X Sekunden im Hintergrund (0 = aus)")
    s.add_argument("--cloud-interval", type=float, default=0.0,
                   help="Cloud-Sync alle X Sekunden im Hintergrund (0 = aus)")

    s = sub.add_parser("sync", help="Mi-Fitness-Export holen")
    s.add_argument("--force", action="store_true")
    s.add_argument("--tool", default=None, help="Pfad zum Export-Werkzeug")
    s.add_argument("--mode", choices=["cloud", "ble", "tool"], default=None,
                   help="Quelle (Standard: config sync_mode)")

    s = sub.add_parser("import", help="JSON-Datei importieren")
    s.add_argument("file")

    s = sub.add_parser("ha", help="Aus Home Assistant lesen")
    s.add_argument("--url", required=True)
    s.add_argument("--token", required=True)
    s.add_argument("--prefix", default="miband_")

    s = sub.add_parser("publish", help="Tagessummen an HA senden")
    s.add_argument("--url", required=True)
    s.add_argument("--token", required=True)

    s = sub.add_parser("summary", help="Tagessummen anzeigen")
    s.add_argument("--day", default=None)

    s = sub.add_parser("metrics", help="vorhandene Metriken")

    s = sub.add_parser("ble", help="einmal per BLE pollen (Band -> LXC)")
    s.add_argument("--tool", default=None, help="BLE-Werkzeug (Standard: band8)")

    s = sub.add_parser("mqtt", help="Tagessummen per MQTT senden")
    s.add_argument("--host", default=None)
    s.add_argument("--port", type=int, default=1883)
    s.add_argument("--user", default=None)
    s.add_argument("--password", default=None)
    s.add_argument("--prefix", default="miband")
    s.add_argument("--interval", type=float, default=300.0)
    s.add_argument("--discovery", action="store_true", help="HA-Discovery-Topics senden")
    s.add_argument("--loop", action="store_true",
                   help="Dauerbetrieb: alle --interval Sekunden neu senden")
    s.add_argument("--from-config", action="store_true",
                   help="Host/Port/Prefix/Intervall aus der config lesen")

    a = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    store = Store(a.db)

    if a.cmd == "serve":
        if a.ble_interval > 0:
            from mibandbridge.ble import run_forever as ble_worker
            threading.Thread(target=ble_worker, args=(store,),
                             kwargs={"interval": a.ble_interval}, daemon=True).start()
        if a.cloud_interval > 0:
            from mibandbridge.cloud import run_forever as cloud_worker
            threading.Thread(target=cloud_worker, args=(store,),
                             kwargs={"interval": a.cloud_interval}, daemon=True).start()
        httpd = serve(a.host, a.port, store, a.token, ble_interval=a.ble_interval)
        print(f"MiBandBridge läuft: http://{a.host}:{a.port}  (DB {a.db})")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            httpd.shutdown()
        return 0

    if a.cmd == "sync":
        n = run_sync(store, force=a.force, tool=a.tool, mode=a.mode)
        print(f"{n} Messwerte importiert")
        return 0

    if a.cmd == "import":
        payload = json.loads(Path(a.file).read_text())
        n = ingest_mi_fitness(store, payload) if "samples" in payload else ingest_flat(store, payload, "import")
        print(f"{n} Messwerte importiert")
        return 0

    if a.cmd == "ha":
        n = ha_states(store, a.url, a.token, a.prefix)
        print(f"{n} Messwerte aus HA übernommen")
        return 0

    if a.cmd == "publish":
        n = ha_publish(a.url, a.token, store)
        print(f"{n} Werte an HA gesendet")
        return 0

    if a.cmd == "summary":
        print(json.dumps(store.summary(a.day), indent=2, ensure_ascii=False))
        return 0

    if a.cmd == "ble":
        from mibandbridge.ble import poll_once
        n = poll_once(store, tool=a.tool)
        print(f"{n} Messwerte per BLE geholt")
        return 0

    if a.cmd == "mqtt":
        from mibandbridge.mqtt import Mqtt, mqtt_loop, publish_once

        if a.from_config:
            a.host = a.host or store.get_config("mqtt_host")
            a.port = int(store.get_config("mqtt_port") or a.port)
            a.prefix = store.get_config("mqtt_prefix") or a.prefix
            a.interval = float(store.get_config("mqtt_interval") or a.interval)
        if not a.host:
            print("Kein MQTT-Host gesetzt (config mqtt_host oder --host).", file=sys.stderr)
            return 2
        if a.loop:
            print(f"MQTT-Loop alle {a.interval}s, Broker {a.host}:{a.port}")
            mqtt_loop(store, a.host, a.port, user=a.user, password=a.password,
                      prefix=a.prefix, interval=a.interval, discovery=True)
            return 0
        with Mqtt(a.host, a.port, user=a.user, password=a.password) as m:
            n = publish_once(store, m, prefix=a.prefix, discovery=a.discovery)
        print(f"{n} MQTT-Topics gesendet")
        return 0

    if a.cmd == "metrics":
        print("\n".join(store.metrics()) or "(noch keine Daten)")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())