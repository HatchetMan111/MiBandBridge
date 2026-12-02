#!/usr/bin/env bash
# Deinstalliert MiBandBridge aus CT 115 (oder MBB_CT_ID).
set -euo pipefail
CT_ID="${MBB_CT_ID:-115}"
if [ ! -f "/etc/pve/lxc/$CT_ID.conf" ]; then
  echo "CT $CT_ID existiert nicht."; exit 1
fi
echo "Stoppe und entferne CT $CT_ID ..."
pct stop "$CT_ID" || true
pct destroy "$CT_ID"
echo "Fertig. Log entfernt: /var/log/mibandbridge-install.log (optional rm)."
