#!/usr/bin/env bash
# MiBandBridge - Einzeiler-Installer fuer Proxmox (Debian 12/13 LXC).
# Erwartet: root-Rechte im Zielsystem, Netzwerk nach github.com.
#
#   bash <(curl -fsSL https://raw.githubusercontent.com/HatchetMan111/MiBandBridge/main/install/mibandbridge.sh)
#
# Variablen (optional):
#   MBB_PORT=8790        HTTP-Port
#   MBB_TOKEN=...        API-Token (sonst zufaellig erzeugt, in /etc/mibandbridge/token)
#   MBB_DB=/var/lib/mibandbridge/mibandbridge.db
set -euo pipefail

PORT="${MBB_PORT:-8790}"
DB="${MBB_DB:-/var/lib/mibandbridge/mibandbridge.db}"
REPO_RAW="${MBB_REPO_RAW:-https://raw.githubusercontent.com/HatchetMan111/MiBandBridge/main}"
APP_DIR=/opt/mibandbridge
LOG=/var/log/mibandbridge-install.log

say() { printf '\n\033[1;32m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[!]\033[0m %s\n' "$*"; }

say "MiBandBridge-Installer (Port $PORT)"
exec > >(tee -a "$LOG") 2>&1

if [ "$(id -u)" -ne 0 ]; then
  warn "Nicht root - versuche sudo."
  exec sudo -E bash "$0" "$@"
fi

# --- Pakete ---------------------------------------------------------------
say "Pakete installieren"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 python3-venv curl ca-certificates >/dev/null

# --- App ------------------------------------------------------------------
say "App nach $APP_DIR"
mkdir -p "$APP_DIR" /var/lib/mibandbridge /etc/mibandbridge
for f in __init__.py __main__.py store.py adapters.py sync.py server.py ble.py mqtt.py; do
  curl -fsSL "$REPO_RAW/mibandbridge/$f" -o "$APP_DIR/$f"
done
mkdir -p "$APP_DIR/bin"
curl -fsSL "$REPO_RAW/bin/miband-ble-poll" -o "$APP_DIR/bin/miband-ble-poll"
chmod +x "$APP_DIR/bin/miband-ble-poll"
ln -sf "$APP_DIR/bin/miband-ble-poll" /usr/local/bin/miband-ble-poll
mkdir -p "$APP_DIR/web"
curl -fsSL "$REPO_RAW/mibandbridge/web/index.html" -o "$APP_DIR/web/index.html"

# --- Token ----------------------------------------------------------------
if [ ! -f /etc/mibandbridge/token ]; then
  head -c 24 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 32 > /etc/mibandbridge/token
  chmod 600 /etc/mibandbridge/token
fi
TOKEN="$(cat /etc/mibandbridge/token)"

# --- Config ---------------------------------------------------------------
cat > /etc/mibandbridge/env <<EOF
MIBANDBRIDGE_DB=$DB
MIBANDBRIDGE_TOKEN=$TOKEN
MIBANDBRIDGE_PORT=$PORT
MBB_BLE_INTERVAL=${MBB_BLE_INTERVAL:-0}
EOF
chmod 600 /etc/mibandbridge/env

# --- systemd --------------------------------------------------------------
say "systemd-Service einrichten"
cat > /etc/systemd/system/mibandbridge.service <<EOF
[Unit]
Description=MiBandBridge - lokale Mi-Band-Daten + Home-Assistant-Anbindung
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
EnvironmentFile=/etc/mibandbridge/env
ExecStart=/usr/bin/python3 $APP_DIR -m mibandbridge serve --host 0.0.0.0 --port $PORT --ble-interval ${MBB_BLE_INTERVAL:-0}
Restart=always
RestartSec=5
User=root

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable mibandbridge >/dev/null 2>&1
systemctl restart mibandbridge

# --- Hinweise: Home-Assistant-Automation ------------------------------------
say "Fertig."
cat <<EOF

  MiBandBridge läuft auf  http://$(hostname -I 2>/dev/null | awk '{print $1}'):$PORT
  API-Token:                 $TOKEN   (auch in /etc/mibandbridge/token)
  Datenbank:                 $DB

  Nächste Schritte:
   1. Datenquelle wählen (docs/QUELLEN.md):
        a) BLE direkt (kein Cloud-Upload): Adapter per USB durchreichen,
             Backend 'band8' installieren, MBB_BLE_INTERVAL setzen, neu starten
        b) Home Assistant:    mibandbridge ha --url http://<ha>:8123 --token <HA-TOKEN>
        c) MQTT/Gadgetbridge: POST /api/ingest mit {"steps":..,"heart_rate":..}
        d) Cloud-Export:      Export-Werkzeug, dann POST /api/sync
   2. Nach HA: mibandbridge mqtt --host <broker> --discovery
      (HA-Discovery, keine Automation nötig) - oder Event-Variante aus
      docs/home-assistant.md

  Log: $LOG
EOF