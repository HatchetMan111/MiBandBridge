"""Mi-Fitness-Cloud-Client (Weg 2: Standard-App).

Liest die Daten, die die Mi-Fitness-App auf dem iPhone in die Mi-Cloud
hochgeladen hat. Braucht KEINEN Bluetooth-Adapter und keine Cloud-Weiterleitung:
die Bridge holt nur ab, sie schickt nichts weg.

    {"user_id": "1234567890", "pass_token": "..."}   -> /etc/mibandbridge/secrets.json

Endpunkte sind bewusst konfigurierbar (config-Tabelle bzw. Umgebungsvariablen),
weil Xiaomi die Huami-API regelmaessig anpasst. Die Bridge laeuft mit den
Defaults, bis ein Endpoint antwortet - dann wird gelernt und gespeichert.
"""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .store import Store, normalize_ts, utcnow

log = logging.getLogger("mibandbridge.cloud")

DEFAULT_BASE = os.environ.get("MBB_CLOUD_BASE", "https://api.huami.com")

# Endpunkt-Kandidaten. Der erste, der mit 200 antwortet, wird in der config
# gespeichert und danach immer zuerst probiert.
ENDPOINTS = {
    "login": ["/v2/accounts/login", "/v1/accounts/login"],
    "activity": ["/v2/health/activity/date", "/v1/health/activity/date"],
    "sleep": ["/v2/health/sleep/date", "/v1/health/sleep/date"],
    "heart_rate": ["/v2/health/heart_rate/date", "/v1/health/heart_rate/date"],
    "device": ["/v2/device/list", "/v1/device/list"],
}


class CloudError(RuntimeError):
    """Mit vollstaendiger Fehlerkette (URL, Status, Body, Ursache)."""


def _secrets_path() -> Path:
    return Path(os.environ.get("MBB_SECRETS", "/etc/mibandbridge/secrets.json"))


def load_secrets() -> dict:
    p = _secrets_path()
    if not p.is_file():
        return {}
    try:
        return json.loads(p.read_text())
    except json.JSONDecodeError as e:
        raise CloudError(f"secrets.json ist kein gueltiges JSON: {p}: {e}") from e


def save_secrets(data: dict) -> None:
    p = _secrets_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    os.chmod(p, 0o600)


def credentials(store: Store | None = None) -> tuple[str, str, str]:
    """(user_id, pass_token, base_url) aus secrets.json + config."""
    s = load_secrets()
    user_id = s.get("user_id") or (store.get_config("cloud_user_id") if store else None) or ""
    token = s.get("pass_token") or (store.get_config("cloud_pass_token") if store else None) or ""
    base = s.get("base_url") or (store.get_config("cloud_base") if store else None) or DEFAULT_BASE
    missing = [n for n, v in (("user_id", user_id), ("pass_token", token)) if not v]
    if missing:
        raise CloudError(
            "Mi-Fitness-Credentials fehlen: " + ", ".join(missing) + ". "
            "In der App (Mi Fitness) anzeigen lassen und in /etc/mibandbridge/secrets.json "
            "eintragen: {\"user_id\": \"...\", \"pass_token\": \"...\"}"
        )
    return user_id, token, base


class MiFitnessClient:
    def __init__(self, user_id: str, pass_token: str, *, base_url: str = DEFAULT_BASE,
                 timeout: float = 20.0, store: Store | None = None):
        self.user_id = user_id
        self.pass_token = pass_token
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.store = store
        self._endpoints = dict(ENDPOINTS)
        if store:
            for key in list(self._endpoints):
                learned = store.get_config(f"endpoint.{key}")
                if learned:
                    self._endpoints[key] = [learned] + [e for e in self._endpoints[key] if e != learned]

    # ------------------------------------------------------------------ HTTP
    def _request(self, path: str, *, params: dict | None = None) -> object:
        url = self.base_url + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, method="GET")
        req.add_header("Accept", "application/json")
        req.add_header("passToken", self.pass_token)
        req.add_header("userId", self.user_id)
        req.add_header("User-Agent", "MiBandBridge/0.1 (+local)")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                raw = r.read().decode("utf-8", "replace")
                log.debug("GET %s -> %s", url, r.status)
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", "replace")[:500]
            except Exception:  # noqa: BLE001 - Fehlerkette soll nie selbst kippen
                body = "<Body nicht lesbar>"
            raise CloudError(
                f"HTTP {e.code} {e.reason} bei GET {url}\n  Body: {body}\n"
                f"  Ursache: {e.__class__.__name__}: {e}"
            ) from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise CloudError(
                f"Verbindung fehlgeschlagen bei GET {url}\n"
                f"  Ursache: {e.__class__.__name__}: {e}"
            ) from e
        if not raw.strip():
            return {}
        try:
            return json.loads(raw)
        except json.JSONDecodeError as e:
            raise CloudError(
                f"Antwort von {url} ist kein JSON: {e}\n  Anfang: {raw[:300]}"
            ) from e

    def _get(self, key: str, params: dict) -> object:
        """Probiert alle bekannten Endpunkte, merkt sich den Treffer."""
        errors = []
        for path in self._endpoints[key]:
            try:
                data = self._request(path, params=params)
            except CloudError as e:
                errors.append(str(e))
                continue
            if self.store and self._endpoints[key][0] != path:
                self.store.set_config(f"endpoint.{key}", path)
                log.info("Endpoint %s gelernt: %s", key, path)
            return data
        raise CloudError(
            f"Alle Endpunkte fuer '{key}' fehlgeschlagen:\n  " + "\n  ".join(errors)
        )

    # -------------------------------------------------------------- Abfragen
    def activity(self, day: str) -> list[dict]:
        return _as_list(self._get("activity", {"date": day, "userId": self.user_id}))

    def sleep(self, day: str) -> list[dict]:
        return _as_list(self._get("sleep", {"date": day, "userId": self.user_id}))

    def heart_rate(self, day: str) -> list[dict]:
        return _as_list(self._get("heart_rate", {"date": day, "userId": self.user_id}))

    def devices(self) -> list[dict]:
        return _as_list(self._get("device", {"userId": self.user_id}))


def _as_list(data: object) -> list[dict]:
    """Die Huami-API liefert mal {data: {...}}, mal {data: [...]}, mal eine Liste."""
    if isinstance(data, list):
        return [d for d in data if isinstance(d, dict)]
    if isinstance(data, dict):
        for key in ("data", "result", "items", "records"):
            inner = data.get(key)
            if isinstance(inner, list):
                return [d for d in inner if isinstance(d, dict)]
            if isinstance(inner, dict):
                return [inner]
        return [data]
    return []


# --------------------------------------------------------------------------
# Normalisierung: Huami-Rohdaten -> Bridge-Samples
# --------------------------------------------------------------------------

def _num(v) -> float | None:
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def normalize_activity(raw: dict, day: str, device: str) -> list[dict]:
    """Schritte/Distanz/Kalorien aus einem Activity-Block."""
    out = []
    summary = raw.get("summary") or raw
    for metric, keys in (
        ("steps", ("steps", "step", "totalSteps")),
        ("distance", ("distance", "dist")),
        ("calories", ("calories", "calorie", "energy")),
        ("floors", ("floors", "floor")),
    ):
        for k in keys:
            if k in summary:
                v = _num(summary[k])
                if v is not None:
                    out.append({"metric": metric, "value": v, "ts": f"{day}T23:59:00Z"})
                break
    return out


def normalize_sleep(raw: dict, day: str, device: str) -> list[dict]:
    """Schlafphasen in Minuten."""
    out = []
    summary = raw.get("summary") or raw
    mapping = {
        "sleep_total": ("totalSleep", "sleepTotal", "total"),
        "sleep_deep": ("deepSleep", "deep"),
        "sleep_light": ("lightSleep", "light"),
        "sleep_rem": ("remSleep", "rem"),
        "sleep_awake": ("awakeSleep", "awake"),
    }
    for metric, keys in mapping.items():
        for k in keys:
            if k in summary:
                v = _num(summary[k])
                if v is not None:
                    out.append({"metric": metric, "value": v, "ts": f"{day}T07:00:00Z"})
                break
    return out


def normalize_heart_rate(raw: dict, day: str, device: str) -> list[dict]:
    out = []
    summary = raw.get("summary") or raw
    for metric, keys in (("resting_heart_rate", ("restingHeartRate", "resting")),
                         ("heart_rate", ("lastHeartRate", "last", "heartRate"))):
        for k in keys:
            if k in summary:
                v = _num(summary[k])
                if v is not None:
                    out.append({"metric": metric, "value": v, "ts": f"{day}T12:00:00Z"})
                break
    return out


def collect(client: MiFitnessClient, *, days: int = 2, device: str = "mi-band") -> list[dict]:
    """Holt die letzten N Tage aus der Cloud und normalisiert alles."""
    samples: list[dict] = []
    today = datetime.now(timezone.utc).date()
    errors: list[str] = []
    for i in range(days):
        day = (today - timedelta(days=i)).isoformat()
        for kind, fn in (("activity", normalize_activity), ("sleep", normalize_sleep),
                         ("heart_rate", normalize_heart_rate)):
            try:
                raw = getattr(client, kind)(day)
            except CloudError as e:
                errors.append(f"{day} {kind}: {e}")
                continue
            for block in raw:
                samples.extend(fn(block, day, device))
    if errors and not samples:
        raise CloudError("Mi-Fitness-Cloud-Abfrage komplett fehlgeschlagen:\n  " +
                         "\n  ".join(errors))
    if errors:
        log.warning("%s Teilergebnisse, %s Fehler", len(samples), len(errors))
    return samples


def sync(store: Store, *, days: int = 2, device: str | None = None) -> int:
    """Kompletter Cloud-Lauf: holen, normalisieren, speichern."""
    from .adapters import ingest_mi_fitness

    user_id, token, base = credentials(store)
    client = MiFitnessClient(user_id, token, base_url=base, store=store)
    devices = []
    try:
        devices = client.devices()
    except CloudError as e:
        log.warning("Geraeteliste nicht lesbar: %s", e)
    label = device or (devices[0].get("deviceName") if devices else None) or "mi-band"
    samples = collect(client, days=days, device=label)
    payload: dict = {"device": label, "model": devices[0].get("model") if devices else None,
                     "samples": samples}
    n = ingest_mi_fitness(store, payload)
    store.set_config("last_cloud_sync", utcnow())
    store.log("cloud", f"{n} Messwerte, {days} Tage, Basis {base}")
    log.info("Cloud-Sync: %s Messwerte von %s", n, label)
    return n

def run_forever(store: Store, *, interval: float = 900.0, days: int = 2) -> None:
    """Endlos-Sync im Hintergrund. Schluckt Fehler, damit der Worker lebt."""
    import time

    while True:
        try:
            n = sync(store, days=days)
            log.info("Cloud-Worker: %s Messwerte", n)
        except CloudError as e:
            store.log("cloud", f"Worker: {e}")
            log.warning("Cloud-Worker fehlgeschlagen:\n%s", e)
        except Exception as e:  # noqa: BLE001 - Worker darf nie sterben
            store.log("cloud", f"Worker unerwartet: {e}")
            log.exception("Cloud-Worker unerwartet fehlgeschlagen")
        time.sleep(interval)
