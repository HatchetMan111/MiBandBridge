#!/usr/bin/env bash
# MiBandBridge - Proxmox-VE-Community-Scripts-konformer Einzeiler-Installer.
#
#   bash -c "$(wget -qLO - https://raw.githubusercontent.com/HatchetMan111/MiBandBridge/main/install/mibandbridge.sh)"
#
# Variablen (optional, vor dem Aufruf exportieren):
#   MBB_CT_ID=115        Container-ID (Standard: naechste freie)
#   MBB_HOSTNAME=MiBandBridge
#   MBB_CORES=2          MBB_MEMORY=2048   MBB_DISK=8
#   MBB_PORT=8790
#   MBB_BLE_INTERVAL=900   BLE-Poll im Hintergrund (0 = aus)
#   MBB_STORAGE=local-lvm  Storage (Standard: erster Thin-Pool, dann ZFS/dir)
#   MBB_BRIDGE=vmbr0
#
# Idempotent: ein zweiter Lauf aktualisiert nur, statt neu zu erstellen.
set -euo pipefail

APP_NAME="MiBandBridge"
APP_DIR="/opt/mibandbridge"
DB_DIR="/var/lib/mibandbridge"
CONF_DIR="/etc/mibandbridge"
# GitHubs raw-CDN cacht "main" minutenlang. Darum wird der aktuelle Commit-SHA
# ueber die API aufgeloest und der Download darauf gepinnt - sonst zieht ein
# Update den Stand von vor dem letzten Push.
REPO_SLUG="${MBB_REPO_SLUG:-HatchetMan111/MiBandBridge}"
REPO_REF="${MBB_REPO_REF:-}"
if [ -z "$REPO_REF" ]; then
  REPO_REF="$(curl -fsSL "https://api.github.com/repos/${REPO_SLUG}/commits/main" 2>/dev/null \
    | awk -F'"' '/"sha":[[:space:]]*"/{print $4; exit}')"
  [ -n "$REPO_REF" ] || REPO_REF="main"
fi
REPO_RAW="${MBB_REPO_RAW:-https://raw.githubusercontent.com/${REPO_SLUG}/${REPO_REF}}"


# --- Vorgaben -------------------------------------------------------------
CT_ID="${MBB_CT_ID:-}"
HOSTNAME="${MBB_HOSTNAME:-MiBandBridge}"
CORES="${MBB_CORES:-2}"
MEMORY="${MBB_MEMORY:-2048}"
DISK="${MBB_DISK:-8}"
PORT="${MBB_PORT:-8790}"
BLE_INTERVAL="${MBB_BLE_INTERVAL:-900}"
CLOUD_INTERVAL="${MBB_CLOUD_INTERVAL:-900}"
MQTT_HOST="${MBB_MQTT_HOST:-}"
MQTT_PORT="${MBB_MQTT_PORT:-1883}"
MQTT_PREFIX="${MBB_MQTT_PREFIX:-miband}"
STORAGE="${MBB_STORAGE:-}"
BRIDGE="${MBB_BRIDGE:-vmbr0}"

# --- Logging: vollstaendige Fehlerkette ----------------------------------
LOG_FILE="/var/log/mibandbridge-install.log"
exec > >(tee -a "$LOG_FILE") 2>&1
on_err() {
  rc=$?
  printf '\n===== FEHLER (Exit %s) =====\n' "$rc"
  printf 'Log: %s\n' "$LOG_FILE"
  printf 'Letzte 40 Zeilen:\n'
  tail -n 40 "$LOG_FILE" || true
  printf 'Debug: MBB_DEBUG=1 %s\n' "$0"
}
trap on_err ERR

say()  { printf '\n\033[1;32m==>\033[0m %s\n' "$*"; }
info() { printf '    %s\n' "$*"; }
warn() { printf '\033[1;33m[!]\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31m[x]\033[0m %s\n' "$*" >&2; exit 1; }
run()  { info "+ $*"; "$@"; }

[ "${MBB_DEBUG:-0}" = "1" ] && set -x

# --- 0) Voraussetzungen ---------------------------------------------------
say "Pruefe Voraussetzungen (Proxmox-Host)"
info "Repo-Stand: ${REPO_SLUG}@${REPO_REF}"
[ "$(id -u)" -eq 0 ] || die "Bitte als root auf dem Proxmox-Host ausfuehren."
command -v pvesh >/dev/null || die "pvesh fehlt - das ist kein Proxmox-Host."
command -v wget  >/dev/null || apt-get install -y -qq wget
command -v curl  >/dev/null || apt-get install -y -qq curl

# --- 1) Container-ID ------------------------------------------------------
if [ -z "$CT_ID" ]; then
  CT_ID="$(pvesh get /cluster/nextid | tr -d '\r\n')"
  [ -n "$CT_ID" ] || die "konnte keine freie CT-ID ermitteln"
  info "naechste freie CT-ID: $CT_ID"
fi
if [ -f "/etc/pve/lxc/$CT_ID.conf" ]; then
  info "CT $CT_ID existiert schon -> Update-Modus"
  EXISTING=1
else
  EXISTING=0
fi

# --- 2) Storage waehlen (Thin-Pool bevorzugt) ----------------------------
# Spalten von "pvesm status -content rootdir":
#   Name($1) Type($2) Status($3) Total($4) Used($5) Available($6) %($7)
# Der Content-Filter steht NICHT als Spalte in der Ausgabe - also nach Typ filtern.
if [ -z "$STORAGE" ]; then
  PM_STATUS="$(pvesm status -content rootdir 2>/dev/null || true)"
  STORAGE="$(printf '%s\n' "$PM_STATUS" | awk 'NR>1 && $3=="active" && $2=="lvmthin" {print $1; exit}')"
  [ -n "$STORAGE" ] || STORAGE="$(printf '%s\n' "$PM_STATUS" | awk 'NR>1 && $3=="active" && $2=="zfs" {print $1; exit}')"
  [ -n "$STORAGE" ] || STORAGE="$(printf '%s\n' "$PM_STATUS" | awk 'NR>1 && $3=="active" && $2=="dir" {print $1; exit}')"
  [ -n "$STORAGE" ] || die "kein aktiver Storage mit rootdir gefunden. Vorhanden:\n${PM_STATUS:-<keine Ausgabe>}"
fi
case "$STORAGE" in
  local) warn "Storage 'local' ist ein dir-Storage auf der Host-Root-Platte - besser MBB_STORAGE=local-lvm setzen." ;;
esac
info "Storage: $STORAGE"

# --- 3) Template ----------------------------------------------------------
TEMPLATE="$(pveam list local 2>/dev/null | awk '/debian-12|debian-13/ {print $1; exit}' | sed 's#local:vztmpl/##')"
if [ -z "$TEMPLATE" ]; then
  say "Lade Debian-Template"
  pveam update >/dev/null
  TEMPLATE="$(pveam available 2>/dev/null \
    | awk '/debian-12-standard|debian-13-standard/ {print $2; exit}')"
  [ -n "$TEMPLATE" ] || die "kein Debian-Template verfuegbar"
  pveam download local "$TEMPLATE"
fi
info "Template: $TEMPLATE"

# --- 4) Container erstellen ----------------------------------------------
if [ "$EXISTING" -eq 0 ]; then
  say "Erstelle LXC $CT_ID ($HOSTNAME)"
  # Format ":<disk>" ist Pflicht, sonst landet das Volume auf der Root-Platte.
  # Das Template ist bei pct create ein POSITIONALES Argument, nicht --ostemplate.
  run pct create "$CT_ID" "local:vztmpl/${TEMPLATE}" \
    --hostname "$HOSTNAME" \
    --cores "$CORES" \
    --memory "$MEMORY" \
    --rootfs "${STORAGE}:${DISK}" \
    --net0 "name=eth0,bridge=${BRIDGE},ip=dhcp" \
    --unprivileged 1 \
    --features "nesting=1,keyctl=1" \
    --onboot 1 \
    --description "MiBandBridge - lokale Mi-Band-Daten (SQLite) + MQTT/Home Assistant"
  pct start "$CT_ID"
else
  say "CT $CT_ID wird weiterverwendet"
  pct start "$CT_ID" 2>/dev/null || true
fi

# --- 5) Auf Netz im Container warten ------------------------------------
say "Warte auf Netz in CT $CT_ID"
for _ in $(seq 1 30); do
  if pct exec "$CT_ID" -- ip -4 -o addr show dev eth0 2>/dev/null | grep -q 'inet '; then
    info "Netz ist da"; break
  fi
  sleep 2
done
pct exec "$CT_ID" -- ip -4 -o addr show dev eth0 2>/dev/null | grep -q 'inet ' \
  || warn "CT $CT_ID hat nach 60s keine IPv4 - Installation koennte scheitern."

# --- 6) App im Container einrichten --------------------------------------
say "Installiere Abhaengigkeiten und App in CT $CT_ID"
pct exec "$CT_ID" -- bash -s "$PORT" "$BLE_INTERVAL" "$CLOUD_INTERVAL" "$REPO_RAW" "${MBB_FORCE_BUILD:-0}" \
  "$MQTT_HOST" "$MQTT_PORT" "$MQTT_PREFIX" <<'INNER'
set -euo pipefail
PORT="$1"; BLE_INTERVAL="$2"; CLOUD_INTERVAL="$3"; REPO_RAW="$4"; FORCE="$5"
MQTT_HOST="$6"; MQTT_PORT="$7"; MQTT_PREFIX="$8"
APP_DIR=/opt/mibandbridge
CONF_DIR=/etc/mibandbridge
DB_DIR=/var/lib/mibandbridge
LOG=/var/log/mibandbridge-install.log
exec > >(tee -a "$LOG") 2>&1
# raw.githubusercontent.com cacht ~5 min: pro Lauf ein eigener Cache-Buster,
# sonst zieht ein Update den alten Stand von vor dem Push.
CB="$(date +%s)"
trap 'rc=$?; echo; echo "===== FEHLER IM CONTAINER (Exit $rc) ====="; tail -n 40 "$LOG"; exit $rc' ERR

export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 curl ca-certificates wget gnupg >/dev/null

if ! command -v node >/dev/null || [ "$(node -v 2>/dev/null | cut -c2- | cut -d. -f1)" -lt 18 ]; then
  curl -fsSL https://deb.nodesource.com/setup_22.x | bash - >/dev/null
  apt-get install -y -qq nodejs >/dev/null
fi

mkdir -p "$APP_DIR/mibandbridge" "$DB_DIR" "$CONF_DIR"
# Paket-Ordner: __main__.py macht "from mibandbridge import ...", also muss das
# Verzeichnis selbst mibandbridge heissen und auf sys.path liegen (WorkingDirectory).
for f in __init__.py __main__.py store.py adapters.py sync.py server.py ble.py mqtt.py cloud.py mifitness.py; do
  curl -fsSL "$REPO_RAW/mibandbridge/$f?cb=$CB" -o "$APP_DIR/mibandbridge/$f"
done
mkdir -p "$APP_DIR/bin"
curl -fsSL "$REPO_RAW/bin/miband-ble-poll?cb=$CB" -o "$APP_DIR/bin/miband-ble-poll"
chmod +x "$APP_DIR/bin/miband-ble-poll"
ln -sf "$APP_DIR/bin/miband-ble-poll" /usr/local/bin/miband-ble-poll

# --- Frontend bauen (React/Vite) ----------------------------------------
if [ ! -f "$APP_DIR/mibandbridge/web/index.html" ] || [ "$FORCE" = "1" ]; then
  TMP="$(mktemp -d)"
  cd "$TMP"
  curl -fsSL "$REPO_RAW/frontend/package.json?cb=$CB" -o package.json
  for f in index.html vite.config.js src/main.jsx src/App.jsx src/style.css; do
    mkdir -p "$(dirname "$f")"
    curl -fsSL "$REPO_RAW/frontend/$f?cb=$CB" -o "$f"
  done
  npm install --no-audit --no-fund --silent
  ./node_modules/.bin/vite build --outDir "$APP_DIR/mibandbridge/web" --emptyOutDir
  cd /
  rm -rf "$TMP"
fi

# --- Token + Config -----------------------------------------------------
if [ ! -f "$CONF_DIR/token" ]; then
  head -c 24 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 32 > "$CONF_DIR/token"
  chmod 600 "$CONF_DIR/token"
fi
TOKEN="$(cat "$CONF_DIR/token")"
cat > "$CONF_DIR/env" <<EOF
MIBANDBRIDGE_DB=$DB_DIR/mibandbridge.db
MIBANDBRIDGE_TOKEN=$TOKEN
MIBANDBRIDGE_PORT=$PORT
MBB_BLE_INTERVAL=$BLE_INTERVAL
MBB_CLOUD_INTERVAL=$CLOUD_INTERVAL
MBB_SECRETS=$CONF_DIR/secrets.json
EOF
chmod 600 "$CONF_DIR/env"

# --- systemd ------------------------------------------------------------
cat > /etc/systemd/system/mibandbridge.service <<EOF
[Unit]
Description=MiBandBridge - lokale Mi-Band-Daten + MQTT/Home Assistant
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$APP_DIR
EnvironmentFile=$CONF_DIR/env
ExecStart=/usr/bin/python3 -m mibandbridge serve --host 0.0.0.0 --port $PORT --ble-interval $BLE_INTERVAL --cloud-interval $CLOUD_INTERVAL
Restart=always
RestartSec=5
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF

# MQTT-Dauerpublisher. Der Dienst liest Host/Port/Prefix aus der config,
# damit er sich aus der Web-UI starten/stoppen lässt.
cat > /etc/systemd/system/mibandbridge-mqtt.service <<UNIT
[Unit]
Description=MiBandBridge - MQTT-Publisher fuer Home Assistant
After=network-online.target mibandbridge.service
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$APP_DIR
EnvironmentFile=$CONF_DIR/env
ExecStart=/usr/bin/python3 -m mibandbridge mqtt --from-config --loop
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
UNIT

# Broker aus den Installationsvariablen in die config schreiben (Start per UI)
if [ -n "$MQTT_HOST" ]; then
  python3 - "$APP_DIR" "$MQTT_HOST" "$MQTT_PORT" "$MQTT_PREFIX" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
from mibandbridge.store import Store
s = Store("/var/lib/mibandbridge/mibandbridge.db")
s.set_config("mqtt_host", sys.argv[2])
s.set_config("mqtt_port", sys.argv[3])
s.set_config("mqtt_prefix", sys.argv[4])
print("MQTT-Host vorkonfiguriert:", sys.argv[2])
PY
fi

systemctl daemon-reload
systemctl enable mibandbridge >/dev/null 2>&1 || true
systemctl restart mibandbridge
sleep 3

# --- Verifikation -------------------------------------------------------
if ! systemctl is-active --quiet mibandbridge; then
  echo "SERVICE NICHT AKTIV. journalctl -u mibandbridge -n 60:"; journalctl -u mibandbridge -n 60 --no-pager; exit 1
fi
if ! curl -fsS "http://127.0.0.1:$PORT/api/health" >/dev/null; then
  echo "WEB UI antwortet nicht auf Port $PORT:"; journalctl -u mibandbridge -n 60 --no-pager; exit 1
fi
echo "Verifikation: Service aktiv, Web UI antwortet auf Port $PORT"
INNER

# --- 7) Ergebnis ---------------------------------------------------------
IP="$(pct exec "$CT_ID" -- ip -4 -o addr show dev eth0 2>/dev/null | awk '{print $4}' | cut -d/ -f1 | head -n1)"
TOKEN="$(pct exec "$CT_ID" -- cat "$CONF_DIR/token" 2>/dev/null | tr -d '\r\n')"
say "Fertig."
cat <<EOF

  $APP_NAME läuft in CT $CT_ID ($HOSTNAME)
  Web UI:      http://${IP:-<CT-IP>}:$PORT
  API-Token:   $TOKEN
  Datenbank:   $DB_DIR/mibandbridge.db (in CT $CT_ID)
  Storage:     $STORAGE (Thin-Pool, Format :$DISK)
  Reboot:      onboot=1, Service Restart=always

  Naechste Schritte:
   1. Datenquelle in der Web UI unter "Quellen" waehlen:
        - Bluetooth direkt  (USB-Adapter am Host durchreichen, Backend band8)
        - Mi-Fitness-Cloud  (user_id + passToken aus der App)
   2. Nach HA:  MQTT-Broker erreichbar? Dann MBB_MQTT_HOST=<broker> setzen und
      den Einzeiler erneut ausfuehren - er startet den Dauer-Publisher
      (HA-Discovery, keine Automation noetig).
      Intervalle: Cloud ${CLOUD_INTERVAL}s, BLE ${BLE_INTERVAL}s

  Logs:        pct exec $CT_ID -- journalctl -u mibandbridge -n 100
  Update:      diesen Einzeiler erneut ausfuehren (idempotent)
  Deinstall:   pct stop $CT_ID && pct destroy $CT_ID
  Reboot-Test: pct reboot $CT_ID && sleep 25 && curl -fsS http://${IP:-<CT-IP>}:$PORT/api/health
EOF