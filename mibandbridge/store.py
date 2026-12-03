"""SQLite-Layer. Ein Datensatz = ein Messwert mit Quelle und Zeitstempel."""

from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    metric      TEXT    NOT NULL,
    ts          TEXT    NOT NULL,          -- ISO8601 UTC, 2026-12-02T17:31:00+00:00
    value       REAL,
    text_value  TEXT,
    unit        TEXT,
    source      TEXT    NOT NULL,          -- mi_fitness | ha | mqtt | manual
    device      TEXT,
    meta        TEXT,                    -- JSON, alles Weitere
    ingested_at TEXT    NOT NULL,
    UNIQUE(metric, ts, source, device)
);
CREATE INDEX IF NOT EXISTS idx_samples_metric_ts ON samples(metric, ts DESC);
CREATE INDEX IF NOT EXISTS idx_samples_ts ON samples(ts DESC);

CREATE TABLE IF NOT EXISTS devices (
    device      TEXT PRIMARY KEY,
    label       TEXT,
    model       TEXT,
    battery     REAL,
    last_seen   TEXT,
    meta        TEXT
);

CREATE TABLE IF NOT EXISTS config (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS ingest_log (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    ts     TEXT NOT NULL,
    source TEXT NOT NULL,
    info   TEXT
);
"""

# Einheiten, damit HA und API sie nicht raten muessen.
UNITS = {
    "steps": "steps",
    "distance": "m",
    "calories": "kcal",
    "floors": "floors",
    "heart_rate": "bpm",
    "resting_heart_rate": "bpm",
    "spo2": "%",
    "stress": "points",
    "sleep_total": "min",
    "sleep_deep": "min",
    "sleep_light": "min",
    "sleep_rem": "min",
    "sleep_awake": "min",
    "battery": "%",
    "weight": "kg",
    "body_fat": "%",
    "vo2max": "ml/kg/min",
    "temperature": "degC",
}


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def local_tz():
    """Bridge-Zeitzone (MBB_TZ, Default Europe/Berlin)."""
    from zoneinfo import ZoneInfo

    name = os.environ.get("MBB_TZ", "Europe/Berlin")
    try:
        return ZoneInfo(name)
    except Exception:  # noqa: BLE001
        return timezone.utc


def normalize_ts(value: str | int | float | None) -> str:
    """Bekommt ISO-String, Unix-Sekunden oder Millisekunden, gibt ISO-UTC."""
    if value is None:
        return utcnow()
    if isinstance(value, (int, float)):
        v = float(value)
        if v > 1e11:  # Millisekunden
            v /= 1000.0
        return datetime.fromtimestamp(v, tz=timezone.utc).isoformat(timespec="seconds")
    s = str(value).strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return utcnow()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def coerce(metric: str, value: Any) -> tuple[float | None, str | None]:
    """Wert in (Zahl, Text) trennen. '7.234' -> 7234, 'tief' -> (None, 'tief')."""
    if value is None:
        return None, None
    if isinstance(value, bool):
        return (1.0 if value else 0.0), None
    if isinstance(value, (int, float)):
        return float(value), None
    s = str(value).strip()
    if s == "":
        return None, None
    # Immer die letzte Zifferngruppe als Nachkommateil: "1.234" -> 1.234,
    # "7.234" -> 7.234, "78,4" -> 78.4. Tausenderpunkte kommen bei
    # Mi-Fitness-Zahlen nicht vor, dafuer aber Dezimalpunkte.
    cleaned = s.replace(",", ".")
    try:
        return float(cleaned), None
    except ValueError:
        return None, s


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    @contextmanager
    def tx(self):
        with self._lock:
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def close(self) -> None:
        self._conn.close()

    # ---------------------------------------------------------------- schreiben
    def put(
        self,
        metric: str,
        value: Any,
        *,
        ts: Any = None,
        source: str = "manual",
        device: str | None = None,
        unit: str | None = None,
        meta: dict | None = None,
    ) -> bool:
        import json

        num, txt = coerce(metric, value)
        tstamp = normalize_ts(ts)
        with self.tx() as c:
            cur = c.execute(
                """INSERT INTO samples (metric, ts, value, text_value, unit, source, device, meta, ingested_at)
                   VALUES (?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(metric, ts, source, device) DO NOTHING""",
                (
                    metric,
                    tstamp,
                    num,
                    txt,
                    unit or UNITS.get(metric),
                    source,
                    device,
                    json.dumps(meta, ensure_ascii=False) if meta else None,
                    utcnow(),
                ),
            )
            return cur.rowcount > 0

    def put_many(self, rows: Iterable[dict]) -> int:
        n = 0
        for r in rows:
            if self.put(
                r["metric"],
                r.get("value"),
                ts=r.get("ts"),
                source=r.get("source", "manual"),
                device=r.get("device"),
                unit=r.get("unit"),
                meta=r.get("meta"),
            ):
                n += 1
        return n

    def touch_device(
        self,
        device: str,
        *,
        label: str | None = None,
        model: str | None = None,
        battery: float | None = None,
        meta: dict | None = None,
    ) -> None:
        import json

        with self.tx() as c:
            c.execute(
                """INSERT INTO devices (device, label, model, battery, last_seen, meta)
                   VALUES (?,?,?,?,?,?)
                   ON CONFLICT(device) DO UPDATE SET
                     label=COALESCE(excluded.label, devices.label),
                     model=COALESCE(excluded.model, devices.model),
                     battery=COALESCE(excluded.battery, devices.battery),
                     last_seen=excluded.last_seen,
                     meta=COALESCE(excluded.meta, devices.meta)""",
                (
                    device,
                    label,
                    model,
                    battery,
                    utcnow(),
                    json.dumps(meta, ensure_ascii=False) if meta else None,
                ),
            )

    def log(self, source: str, info: str = "") -> None:
        with self.tx() as c:
            c.execute("INSERT INTO ingest_log (ts, source, info) VALUES (?,?,?)", (utcnow(), source, info))

    def get_config(self, key: str, default: str | None = None) -> str | None:
        with self._lock:
            return self._get_config(key, default)

    def _get_config(self, key: str, default: str | None = None) -> str | None:
        row = self._conn.execute("SELECT value FROM config WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def set_config(self, key: str, value: str) -> None:
        with self.tx() as c:
            c.execute(
                "INSERT INTO config (key, value) VALUES (?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )

    # ------------------------------------------------------------------ lesen
    def latest(self, metric: str, device: str | None = None) -> sqlite3.Row | None:
        sql = "SELECT * FROM samples WHERE metric=?"
        args: list[Any] = [metric]
        if device:
            sql += " AND device=?"
            args.append(device)
        sql += " ORDER BY ts DESC LIMIT 1"
        with self._lock:
            return self._conn.execute(sql, args).fetchone()

    def series(self, metric: str, *, since: str | None = None, limit: int = 500) -> list[sqlite3.Row]:
        sql = "SELECT * FROM samples WHERE metric=?"
        args: list[Any] = [metric]
        if since:
            sql += " AND ts >= ?"
            args.append(normalize_ts(since))
        sql += " ORDER BY ts ASC LIMIT ?"
        args.append(limit)
        with self._lock:
            return list(self._conn.execute(sql, args))

    def series_agg(self, metric: str, *, since: str | None = None,
                   agg: str = "day", limit: int = 500) -> list[sqlite3.Row]:
        """Zeitreihe aggregiert (day=pro Tag, hour=pro Stunde, week=pro Woche).

        liefert {ts, value, min, max, avg, count} - fuer Charts mit Achsen.
        """
        if agg not in ("day", "hour", "week"):
            return self.series(metric, since=since, limit=limit)
        # Bucket wird aus ts gebildet; day/hour ueber substr, week ueber strftime.
        fn = {"day": "substr(ts, 1, 10)",
              "hour": "substr(ts, 1, 13)",
              "week": "strftime('%Y-W%W', ts)"}[agg]
        sql = (f"SELECT {fn} AS bucket, value, ts FROM samples "
               f"WHERE metric=?")
        args: list = [metric]
        if since:
            sql += " AND ts >= ?"
            args.append(normalize_ts(since))
        sql += " ORDER BY ts ASC"
        with self._lock:
            raw = list(self._conn.execute(sql, args))
        buckets: dict[str, list] = {}
        for r in raw:
            key = r["bucket"]
            if agg == "day":
                key = r["ts"][:10]
            buckets.setdefault(key, []).append(r["value"])
        out = []
        for key in sorted(buckets):
            vals = [v for v in buckets[key] if v is not None]
            if not vals:
                continue
            if agg == "day":
                ts = f"{key}T12:00:00+00:00"   # Mittag UTC = lokal derselbe Tag
            elif agg == "hour":
                ts = f"{key}:00:00+00:00"
            else:
                ts = key
            out.append({
                "bucket": key, "ts": ts, "value": round(sum(vals) / len(vals), 2),
                "min": min(vals), "max": max(vals),
                "avg": round(sum(vals) / len(vals), 2), "count": len(vals),
            })
        return out[-limit:]

    def metric_range(self) -> dict:
        with self._lock:
            rows = list(self._conn.execute(
                "SELECT metric, MIN(ts) AS first, MAX(ts) AS last, COUNT(*) AS n "
                "FROM samples GROUP BY metric"))
        return {r["metric"]: {"first": r["first"], "last": r["last"],
                              "count": r["n"]} for r in rows}

    def metrics(self) -> list[str]:
        with self._lock:
            return [r["metric"] for r in self._conn.execute(
                "SELECT DISTINCT metric FROM samples ORDER BY metric")]

    def recent_log(self, limit: int = 20) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(
                "SELECT * FROM ingest_log ORDER BY id DESC LIMIT ?", (limit,))]

    def devices(self) -> list[sqlite3.Row]:
        with self._lock:
            return list(self._conn.execute("SELECT * FROM devices ORDER BY last_seen DESC"))

    def summary(self, day: str | None = None) -> dict[str, Any]:
        """Tageswerte: Summe fuer Zaehler, letzter Wert fuer Momentanwerte."""
        now = datetime.now(timezone.utc)
        tz = local_tz()
        date = day or now.astimezone(tz).date().isoformat()
        try:
            # day = lokaler Kalendertag -> UTC-Fenster [00:00, 24:00) lokal
            first_local = datetime.fromisoformat(date).replace(tzinfo=tz)
            first = first_local.astimezone(timezone.utc)
            last = (first_local + timedelta(days=1)).astimezone(timezone.utc)
        except ValueError:
            first, last = now, now
        # Immer den vollen Tag betrachten (auch ohne day-Argument), sonst
        # fallen Samples von "vorhin" raus, wenn der UTC-Tag schon gewechselt hat.
        lo = first.isoformat(timespec="seconds")
        hi = last.isoformat(timespec="seconds")   # exklusiv: < hi
        additive = {"steps", "distance", "calories", "floors", "sleep_total", "sleep_deep",
                    "sleep_light", "sleep_rem", "sleep_awake", "active_minutes"}
        out: dict[str, Any] = {}
        with self._lock:
            for metric in self.metrics():
                rows = self._conn.execute(
                    "SELECT value, ts FROM samples WHERE metric=? AND ts >= ? AND ts < ? ORDER BY ts ASC",
                    (metric, lo, hi),
                ).fetchall()
                if not rows:
                    continue
                if metric in additive:
                    out[metric] = round(sum(r["value"] or 0 for r in rows), 2)
                else:
                    out[metric] = rows[-1]["value"]
                out[metric + "__ts"] = rows[-1]["ts"]
        return out