# MiBandBridge

Lokale Sammelstelle für die Daten deines **Xiaomi Smart Band 9** — ohne
Cloud-Upload, mit SQLite im LXC und MQTT/REST-Anbindung an Home Assistant.

```
Band 9 ──BLE──► USB-Adapter am Proxmox-Host ──► LXC: MiBandBridge
-band8-Backend          │                       │
                        │                       ├─ SQLite (samples, devices)
                        │                       ├─ REST + Web-UI :8790
                        │                       └─ MQTT ──► Home Assistant
                        └─ (kein Cloud-Kontakt)
```

## Installation (Proxmox-LXC)

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/HatchetMan111/MiBandBridge/main/install/mibandbridge.sh)
```

Danach: `http://<lxc-ip>:8790` (Token in `/etc/mibandbridge/token`).

## CLI

```bash
mibandbridge serve --port 8790 [--ble-interval 900]
mibandbridge ble                        # ein BLE-Poll (Band -> LXC)
mibandbridge mqtt --host <broker> --discovery
mibandbridge sync --force               # Cloud-Export (optional)
mibandbridge ha --url http://ha:8123 --token TOKEN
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
| POST | `/api/ingest/ha` | aus HA lesen |
| POST | `/api/sync` | Cloud-Export anstoßen |

Header `X-Token: <token>` ist Pflicht, sobald ein Token gesetzt ist.

## MQTT

`mibandbridge mqtt --host <broker> --discovery` sendet pro Metrik
`<prefix>/<metrik>/state` plus Home-Assistant-Discovery unter
`homeassistant/sensor/miband_<metrik>/config`. Keine Automation nötig.

## Datenmodell

`samples(metric, ts, value, text_value, unit, source, device, meta)` —
eine Zeile pro Messwert, `source` ∈ `mi_fitness | ha | mqtt | ble | manual`.
Doppelte `(metric, ts, source, device)` werden überschrieben (idempotent).

## Tests

```bash
python3 -m unittest discover -s tests -v     # 11 Tests
```

## Geräte-Support

| Band | BLE-Backend | Status |
|---|---|---|
| Band 8 | `band8` | Protokoll verifiziert (auth + Akku + Notification) |
| Band 9 | `band8` (gleiches Protokoll) | Gadgetbridge liest es, Backend-Freigabe testen |
| Band 10 | `mibandctl` | Gadgetbridge-Backend |

Auth-Key (`encrypt_key`) holt `huami-token` aus den Mi-Servern — einmalig,
dann bleibt alles lokal.