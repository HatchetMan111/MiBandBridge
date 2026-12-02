# MiBandBridge

Lokale Anwendung für die Daten deines **Xiaomi Smart Band** — zwei Wege, ein
Ziel (SQLite im LXC), plus MQTT-Anbindung an Home Assistant. **Kein Cloud-Upload**,
die Bridge liest nur.

```
Weg 1 (BLE)     Band ──BLE──► USB-Adapter am Proxmox-Host ──► LXC ──┐
                                                                    ├─► SQLite ─► REST/Web-UI :8790
Weg 2 (Cloud)   Mi Fitness (iOS) ──► Mi-Cloud ──► Bridge (nur abholen)┘         │
                                                                    └─► MQTT ─► Home Assistant
```

## Einzeiler-Installation (Proxmox-Host, als root)

```bash
bash -c "$(wget -qLO - https://raw.githubusercontent.com/HatchetMan111/MiBandBridge/main/install/mibandbridge.sh)"
```

Das Script erstellt einen **unprivilegierten LXC** mit der **nächsten freien
CT-ID** (Standard: 2 vCPU, 2 GB RAM, 8 GB Disk), wählt automatisch einen
**Thin-Pool** (`lvmthin`, sonst ZFS/dir) als Storage, baut das React/Vite-Frontend
im Container, richtet den systemd-Service ein und verifiziert Service + Web-UI.

Variablen:

```bash
MBB_CT_ID=120 MBB_PORT=8790 MBB_BLE_INTERVAL=900 MBB_STORAGE=local-lvm \
  bash -c "$(wget -qLO - .../install/mibandbridge.sh)"
```

Danach: **http://<CT-IP>:8790** (Token steht in `/etc/mibandbridge/token` und wird
der UI automatisch injiziert).

## Update / Deinstall / Reboot-Test

```bash
# Update (idempotent, gleicher Einzeiler)
bash -c "$(wget -qLO - .../install/mibandbridge.sh)"

# Deinstall
bash -c "$(wget -qLO - .../install/uninstall.sh)"

# Reboot-Test
pct reboot <CT-ID> && sleep 25 && curl -fsS http://<CT-IP>:8790/api/health
```

## Bedienung

| Tab | Inhalt |
|---|---|
| Übersicht | Tagessummen (Schritte, HF, Schlaf, Akku …) + Geräte |
| Verlauf | Metrik wählen, Sparkline + Rohwerte |
| Quellen | BLE-Status + Poll-Button, Cloud-Credentials + Sync-Button |
| Einstellungen | Modus, Intervalle, letzte Ereignisse, Wartung |

## Datenquellen

### Weg 1 — Bluetooth direkt (ohne Cloud)

1. USB-Bluetooth-Adapter am Proxmox-Host, an den LXC durchreichen
   (`qm set <vmid> -usb0 host=...`).
2. Backend installieren, das das Band-Protokoll spricht:
   `band8` ([Shunamxiao/xiaomi-band8](https://github.com/Shunamxiao/xiaomi-band8),
   verifiziert für Band 8, gleiches Protokoll für Band 9) oder
   `mibandctl` ([miband-mcp](https://github.com/kirisawa-subaru/miband-mcp)).
3. Einmal-Paarung: `encrypt_key` (16 Byte) mit
   [`huami-token`](https://codeberg.org/argrento/huami-token) holen.
4. In der UI „BLE-Poll starten“ oder `MBB_BLE_INTERVAL=900` setzen.

### Weg 2 — Mi-Fitness-Cloud (Standard-App)

Die App auf dem iPhone synchronisiert mit der Mi-Cloud. Die Bridge holt die
Daten von dort — sie sendet nichts weg.

1. `user_id` + `passToken` besorgen — Schritt für Schritt in
   [docs/TOKEN.md](docs/TOKEN.md) (Browser-Cookie, Android-App-Daten, iPhone).
2. Unter „Quellen“ eintragen (liegen danach in
   `/etc/mibandbridge/secrets.json`, Modus 600).
3. „Cloud-Sync starten“.

Endpunkte sind konfigurierbar (`cloud_base`, `endpoint.<art>` in der config),
weil Xiaomi die Huami-API ändert. Die Bridge lernt den ersten Endpunkt, der
antwortet, und speichert ihn.

### Weg 3 — Home Assistant / MQTT

```bash
mibandbridge mqtt --host <broker> --port 1883 --discovery
```

Sendet `<prefix>/<metrik>/state` plus HA-Discovery unter
`homeassistant/sensor/miband_<metrik>/config` — keine Automation nötig.

## CLI

```bash
mibandbridge serve --port 8790 [--ble-interval 900]
mibandbridge sync            # Modus aus der config (Standard: cloud)
mibandbridge ble             # ein BLE-Poll
mibandbridge mqtt --host <broker> --discovery
mibandbridge ha --url http://ha:8123 --token <TOKEN>
mibandbridge summary --day 2026-12-02
```

## REST

| Methode | Pfad | Zweck |
|---|---|---|
| GET  | `/api/health` | Health-Check (ohne Token) |
| GET  | `/api/summary?day=…` | Tagessummen |
| GET  | `/api/status` | Modus, Readiness, letzte Läufe, Log |
| GET  | `/api/metrics` · `/api/series` · `/api/devices` | Rohdaten |
| POST | `/api/ingest` | `{device, samples:[…]}` |
| POST | `/api/sync/cloud` · `/api/sync/ble` | Sync anstoßen |
| POST | `/api/secrets` | Cloud-Credentials speichern |

`X-Token: <token>` ist für `/api/*` Pflicht (Ausnahme `/api/health`).

## Tests

```bash
python3 -m unittest discover -s tests -v      # 16 Tests
cd frontend && npm install && npm run build   # React/Vite-Build
```

## Cloud-Zugang

Der Cloud-Weg braucht `user_id` + `passToken`. Beides steht in [docs/TOKEN.md](docs/TOKEN.md):
Anmeldung auf `account.xiaomi.com` (sid=miothealth) → Devtools → Cookies.
Ohne Cloud-Token geht auch **nur BLE** (`docs/QUELLEN.md`).

Wenn dir das Token-Handling zu fragil ist: die gepflegte HA-Integration
[MilFitnessHass](https://github.com/batareya16/MiFitnessHass) loggt mit
Benutzername/Passwort/2FA ein und holt den Token selbst — parallel zur Bridge nutzbar.

## MQTT in der Weboberfläche

Unter **Quellen → Weg 3** stehen Broker-Host, Port und Topic-Prefix; ein Klick auf
„Publisher starten" legt den systemd-Dienst `mibandbridge-mqtt` an und schaltet ihn
frei, „Jetzt senden" publiziert sofort, „Stoppen" nimmt ihn wieder aus dem Verkehr.
Den Status (Host, letztes Publish, aktiv) zeigt auch der Tab **Einstellungen**.

## Feature-Ideen

Siehe [docs/FEATURES.md](docs/FEATURES.md) — priorisierte Vorschläge für
Aktivitätstracking älterer Menschen (Stufe 1 bis 3, inkl. Datenschutz).

## Sicherheitshinweis

Die Web-UI und API liegen auf `0.0.0.0` und sind damit im LAN erreichbar. Der
API-Token schützt `/api/*`, steckt aber im ausgelieferten `index.html` — wer die
Seite laden kann, hat ihn. Für den Heimgebrauch gedacht; nicht ohne Firewall/
VPN ins Internet stellen. Die Datenbank enthält Gesundheitsdaten (Schlaf, HF,
Gewicht) — entsprechend behandeln.

## Projektstruktur

```
mibandbridge/        Python-Backend (nur stdlib)
  store.py           SQLite-Layer
  adapters.py        Quellen -> Store
  cloud.py           Mi-Fitness-Cloud (Weg 2)
  ble.py             BLE-Poll (Weg 1)
  mqtt.py            MQTT-Publisher + HA-Discovery
  server.py          HTTP + React-UI
  web/               Vite-Build (wird vom Installer erzeugt)
frontend/            React + Vite
bin/miband-ble-poll  BLE-Backend-Adapter
install/             Proxmox-Einzeiler + Deinstall
deploy/              systemd-Unit
tests/               16 Tests
```