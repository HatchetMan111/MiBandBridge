"""Synchronisation: Mi-Fitness-Cloud -> SQLite.

Der CLI-Adapter ruft ein externes Export-Werkzeug auf (mi_fitness_data_bridge,
siehe docs/QUELLEN.md) und schiebt dessen JSON in den Store. So bleibt die
Cloud-Anbindung austauschbar und die Bridge selbst cloudfrei.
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
             timeout: float = 120.0) -> int:
    tool = tool or store.get_config("export_tool") or DEFAULT_TOOL
    last = store.get_config("last_sync")
    if last and not force:
        log.debug("letzter Sync %s, force=False -> skip", last)
        return 0
    cmd = [tool, "--json", "-"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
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