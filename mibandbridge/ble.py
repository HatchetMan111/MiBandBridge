"""BLE-Collector: Band -> LXC, ohne Cloud.

Der LXC braucht einen Bluetooth-Adapter, der in Band-Reichweite liegt
(USB-Dongle am Proxmox-Host, per USB- Passthrough). Gedacht ist ein
Sammel-Worker, der im Abstand von MBB_BLE_INTERVAL das Band per BLE pollen
und die Werte in den Store schreiben kann.

Verbindung und Authentifizierung laufen ueber ein externes BLE-Werkzeug
(Standard: 'band8', siehe docs/QUELLEN.md). Die Bridge bringt absichtlich
keinen eigenen BLE-Stack mit - das Protokoll (AES-CCM, HKDF, cmd 26/27) ist
hersteller-spezifisch und wird von den Projekten
Shunamxiao/xiaomi-band8 bzw. Gadgetbridge gepflegt.
"""

from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path
from datetime import datetime, timezone

from .store import Store

log = logging.getLogger("mibandbridge.ble")

DEFAULT_TOOL = "miband-ble-poll"


def _tool_path(store: Store) -> str:
    return store.get_config("ble_tool") or DEFAULT_TOOL


def _now() -> str:
    from .store import utcnow

    return utcnow()


def poll_once(store: Store, *, tool: str | None = None, timeout: float = 30.0) -> int:
    """Ein BLE-Poll: Werkzeug aufrufen, JSON vom Typ samples einspeisen."""
    from .adapters import ingest_mi_fitness

    tool = tool or _tool_path(store)
    # Das mitgelieferte Werkzeug nimmt kein "poll"-Unterkommando, Fremd-Backends
    # (band8, mibandctl) schon.
    cmd = [tool, "--json"] if Path(tool).name.startswith("miband-ble-poll") else [tool, "poll", "--json"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        store.log("ble", f"Werkzeug fehlt: {tool}")
        log.warning("BLE-Werkzeug %s nicht gefunden", tool)
        return 0
    except subprocess.TimeoutExpired:
        store.log("ble", "Timeout")
        return 0
    if proc.returncode != 0:
        store.log("ble", f"Exit {proc.returncode}: {proc.stderr.strip()[:200]}")
        return 0
    try:
        payload = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError:
        store.log("ble", "ungültiges JSON")
        return 0
    if not payload.get("samples"):
        log.debug("BLE-Poll ohne Daten")
        return 0
    store.set_config("last_ble_poll", _now())
    if payload.get("battery") is not None:
        payload.setdefault("samples", []).append({"metric": "battery", "value": payload["battery"]})
        payload["battery"] = None  # nicht doppelt (Samples-Variante zaehlt)
    return ingest_mi_fitness(store, payload)


def run_forever(store: Store, *, interval: float = 900.0, tool: str | None = None) -> None:
    """Endlos-Poll im Hintergrund (daemon)."""
    import time

    while True:
        try:
            poll_once(store, tool=tool)
        except Exception as e:  # Worker darf nie sterben
            log.exception("BLE-Poll fehlgeschlagen: %s", e)
            store.log("ble", f"Fehler: {e}")
        time.sleep(interval)