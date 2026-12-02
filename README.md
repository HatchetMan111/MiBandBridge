# MiBandBridge

Lokale Sammelstelle für die Daten deines **Xiaomi Smart Band 9** — ohne Cloud,
ohne Vendor-App, mit SQLite im LXC und Anbindung an Home Assistant.

```
Band 9 ──BLE──► Mi Fitness (iOS) ──Sync──► Mi-Fitness-Cloud
                                             │
                          ┌──────────────────┴───────────────────┐
                          ▼                                      ▼
                 Export-Werkzeug (CLI)                    Home Assistant
                          │                                      │
                          └──────────► MiBandBridge ◄────────────┘
                                          │
                                 SQLite + REST + Web-UI
```

## Was das ist / nicht ist

- **Kein** BLE-Stack im LXC: Der LXC kann nicht direkt mit dem Band reden
  (BLE braucht einen physischen Adapter beim Band, nicht beim Server).
- **Aber:** die Daten, die in der Mi-Fitness-Cloud liegen, lassen sich per
  Export-Werkzeug in den LXC ziehen — genau das macht dieses Projekt.
- Zusätzlich nimmt die Bridge MQTT/JSON entgegen (z. B. von Gadgetbridge auf
  einem Android-Gerät) und liest optional direkt aus Home Assistant.

## Installation (Proxmox-LXC)

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/HatchetMan111/MiBandBridge/main/install/mibandbridge.sh)
```

Danach: `http://<lxc-ip>:8790` (Token steht in `/etc/mibandbridge/token`).

## CLI

```bash
mibandbridge serve --port 8790          # Web-UI + REST
mibandbridge sync --force               # Mi-Fitness-Export holen
mibandbridge import datei.json          # JSON einspeisen
mibandbridge ha --url http://ha:8123 --token TOKEN
mibandbridge publish --url http://ha:8123 --token TOKEN
mibandbridge summary --day 2026-12-02
```

## REST

| Methode | Pfad | Zweck |
|---|---|---|
| GET  | `/api/summary?day=YYYY-MM-DD` | Tagessummen |
| GET  | `/api/metrics` | vorhandene Metriken |
| GET  | `/api/series?metric=steps&since=…` | Rohreihen |
| GET  | `/api/devices` | Geräte + Akku |
| POST | `/api/ingest` | `{device, samples:[…]}` oder flaches Dict |
| POST | `/api/ingest/ha` | `{base_url, token, prefix}` aus HA lesen |
| POST | `/api/sync` | Mi-Fitness-Export anstoßen |

Header `X-Token: <token>` ist Pflicht, sobald ein Token gesetzt ist.

## Datenmodell

` samples(metric, ts, value, text_value, unit, source, device, meta) ` —
eine Zeile pro Messwert, `source` ∈ `mi_fitness | ha | mqtt | manual | import`.
Doppelte `(metric, ts, source, device)` werden überschrieben (idempotent).

## Tests

```bash
python3 -m unittest discover -s tests -v
```