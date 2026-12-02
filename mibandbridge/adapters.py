"""Adapter: Datenquellen -> Store.

Jede Quelle schreibt ueber put()/put_many() in dieselbe SQLite-DB. Ein Adapter
darf nie werfen, ohne zu loggen - der Server soll weiterlaufen.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from typing import Any

from .store import Store

log = logging.getLogger("mibandbridge.adapters")

# Was Mi Fitness / Gadgetbridge liefern koennen, plus was HA daraus macht.
HA_ENTITY = {
    "steps": "sensor",
    "distance": "sensor",
    "calories": "sensor",
    "floors": "sensor",
    "heart_rate": "sensor",
    "resting_heart_rate": "sensor",
    "spo2": "sensor",
    "stress": "sensor",
    "sleep_total": "sensor",
    "sleep_deep": "sensor",
    "sleep_light": "sensor",
    "sleep_rem": "sensor",
    "sleep_awake": "sensor",
    "battery": "sensor",
    "weight": "sensor",
    "body_fat": "sensor",
    "vo2max": "sensor",
}


def ingest_mi_fitness(store: Store, payload: dict, device: str | None = None) -> int:
    """Nimmt ein normalisiertes Dict aus dem Mi-Fitness-Export (CLI/MCP).

    Erwartet: {"device": "...", "model": "...", "battery": 80,
               "samples": [{"metric": "steps", "ts": ..., "value": 8123}, ...]}
    """
    device = device or payload.get("device") or "mi-band"
    rows = []
    if payload.get("battery") is not None:
        rows.append({"metric": "battery", "value": payload["battery"],
                     "ts": payload.get("ts"), "source": "mi_fitness", "device": device})
    for s in payload.get("samples") or []:
        metric = s.get("metric")
        if not metric:
            continue
        rows.append(
            {
                "metric": metric,
                "value": s.get("value"),
                "ts": s.get("ts") or s.get("time") or s.get("date"),
                "source": "mi_fitness",
                "device": device,
                "unit": s.get("unit"),
                "meta": {k: v for k, v in s.items() if k not in ("metric", "value", "ts", "unit")},
            }
        )
    n = store.put_many(rows)
    if payload.get("battery") is not None:
        store.touch_device(device, label=payload.get("label"), model=payload.get("model"),
                           battery=payload.get("battery"))
    store.touch_device(device, label=payload.get("label"), model=payload.get("model"),
                       battery=payload.get("battery"))
    store.log("mi_fitness", f"{n} Messwerte von {device}")
    log.info("mi_fitness: %s Messwerte von %s", n, device)
    return n


def ingest_flat(store: Store, data: dict, source: str, device: str | None = None) -> int:
    """Flaches Dict {metrik: wert} - das Format von MQTT/HA/JSON-Import."""
    device = device or data.get("device") or source
    rows = []
    for key, value in data.items():
        if key in ("device", "model", "battery", "ts", "time", "label"):
            continue
        rows.append({"metric": key, "value": value, "source": source, "device": device})
    if data.get("battery") is not None:
        store.touch_device(device, label=data.get("label"), model=data.get("model"),
                           battery=data.get("battery"))
    n = store.put_many(rows)
    store.log(source, f"{n} Messwerte von {device}")
    return n


def ha_request(base_url: str, token: str, path: str, *, method: str = "GET",
               body: dict | None = None, timeout: float = 10.0) -> Any:
    url = base_url.rstrip("/") + path
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read().decode()
    return json.loads(raw) if raw else None


def ha_states(store: Store, base_url: str, token: str, prefix: str = "miband_") -> int:
    """Liest Sensor-States aus HA und schreibt sie in die DB."""
    try:
        states = ha_request(base_url, token, "/api/states")
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, json.JSONDecodeError) as e:
        store.log("ha", f"Fehler: {e}")
        log.warning("HA-Abfrage fehlgeschlagen: %s", e)
        return 0
    rows = []
    for st in states or []:
        eid = st.get("entity_id", "")
        if not eid.startswith("sensor."):
            continue
        local = eid.split(".", 1)[1]
        if prefix and not local.startswith(prefix):
            continue
        metric = local[len(prefix):] if prefix else local
        attrs = st.get("attributes") or {}
        if st.get("state") in (None, "unknown", "unavailable", ""):
            continue
        rows.append(
            {
                "metric": metric,
                "value": st.get("state"),
                "ts": st.get("last_updated"),
                "source": "ha",
                "device": attrs.get("device") or "mi-band",
                "unit": attrs.get("unit_of_measurement"),
            }
        )
    n = store.put_many(rows)
    store.log("ha", f"{n} Messwerte")
    log.info("HA: %s Messwerte", n)
    return n


def ha_publish(base_url: str, token: str, store: Store, *, prefix: str = "miband_",
               device: str = "mi-band") -> int:
    """Haust die gesammelten Tagessummen als HA-Sensoren ein (REST -> Minimieren).

    Nutzt den Umweg ueber die Event-API: 'mibandbridge_ingest' ist ein
    Custom-Event, das die HA-Automation (siehe docs/home-assistant.md) abgreift.
    Rueckgabe = Anzahl publizierter Entitaeten.
    """
    summary = store.summary()
    payload = {
        "device": device,
        "samples": [{"metric": k, "value": v} for k, v in summary.items() if not k.endswith("__ts")],
    }
    try:
        ha_request(base_url, token, "/api/events/mibandbridge_ingest", method="POST", body=payload)
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError) as e:
        store.log("ha", f"Publish fehlgeschlagen: {e}")
        log.warning("HA-Publish fehlgeschlagen: %s", e)
        return 0
    n = len(payload["samples"])
    store.log("ha", f"{n} Entitaeten publiziert")
    return n