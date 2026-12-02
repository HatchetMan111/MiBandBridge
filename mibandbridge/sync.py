"""Synchronisations-Layer: zwei Wege, ein Ziel (SQLite).

    cloud  - Mi-Fitness-Cloud (Standard-App auf dem iPhone), Standard
    ble    - direkt per Bluetooth vom Band (braucht USB-Adapter am Host)
    tool   - externes Export-Werkzeug (Fallback, falls die API sich aendert)
"""

from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path

from .adapters import ingest_mi_fitness
from .store import Store, utcnow

log = logging.getLogger("mibandbridge.sync")

DEFAULT_TOOL = "mi-fitness-export"


def run_sync(store: Store, *, force: bool = False, tool: str | None = None,
             timeout: float = 120.0, mode: str | None = None) -> int:
    mode = mode or store.get_config("sync_mode") or "cloud"
    if mode == "ble":
        from .ble import poll_once

        return poll_once(store, tool=tool)
    if mode == "tool":
        return _run_tool(store, force=force, tool=tool, timeout=timeout)

    from .cloud import CloudError, sync as cloud_sync

    try:
        return cloud_sync(store)
    except CloudError as e:
        store.log("cloud", f"Fehler: {e}")
        log.error("Cloud-Sync fehlgeschlagen:\n%s", e)
        raise


def _run_tool(store: Store, *, force: bool, tool: str | None, timeout: float) -> int:
    tool = tool or store.get_config("export_tool") or DEFAULT_TOOL
    last = store.get_config("last_sync")
    if last and not force:
        log.debug("letzter Sync %s, force=False -> skip", last)
        return 0
    try:
        proc = subprocess.run([tool, "--json", "-"], capture_output=True, text=True,
                              timeout=timeout)
    except FileNotFoundError:
        store.log("sync", f"Werkzeug fehlt: {tool}")
        log.warning("Export-Werkzeug %s nicht gefunden", tool)
        return 0
    except subprocess.TimeoutExpired:
        store.log("sync", "Timeout")
        return 0
    if proc.returncode != 0:
        store.log("sync", f"Exit {proc.returncode}: {proc.stderr.strip()[:300]}")
        log.warning("Sync fehlgeschlagen: %s", proc.stderr.strip()[:300])
        return 0
    try:
        payload = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError:
        store.log("sync", "ungültiges JSON vom Export-Werkzeug")
        return 0
    n = ingest_mi_fitness(store, payload)
    store.set_config("last_sync", utcnow())
    return n