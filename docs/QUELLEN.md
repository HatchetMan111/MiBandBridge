# Datenquellen — der direkte Weg (kein Cloud-Upload)

## A. BLE direkt: Band → LXC (bevorzugt)

Voraussetzungen:

1. **Bluetooth-Adapter am Proxmox-Host** (USB-Dongle, in Band-Reichweite),
   per `qm set <vmid> -usb0 host=...` an den LXC durchreichen.
2. **Backend, das das Band-Protokoll spricht.** Die Bridge bringt bewusst
   keinen eigenen BLE-Stack mit — das Protokoll (AES-CCM, HKDF-SHA256,
   cmd 26/27) pflegen diese Projekte:

   | Backend | Projekt | Band |
   |---|---|---|
   | `band8` | [Shunamxiao/xiaomi-band8](https://github.com/Shunamxiao/xiaomi-band8) | Band 8 (FE95-GATT), Protokoll verifiziert |
   | `mibandctl` | [kirisawa-subaru/miband-mcp](https://github.com/kirisawa-subaru/miband-mcp) | Band 10, Gadgetbridge-Backend |

   Für Band 9 liegt dasselbe Xiaomi-Protobuf-Protokoll vor (Gadgetbridge
   nutzt es), aber die wenigsten Backend-Projekte haben es explizit
   freigegeben — teste `band8` zuerst.

3. **Einmal-Paarung.** Das Band muss in den Modus „Mit neuem Telefon
   verbinden". Neuere Bänder verlangen einen Auth-Key (`encrypt_key`), den
   `huami-token` aus den Mi-Servern holt:

   ```bash
   pip install huami-token
   huami-token --method xiaomi --email <mail> --password <pw> --bt_keys
   ```

   Der Key ist 16 Byte und wird beim Backend hinterlegt — nicht in der Bridge.

### Betrieb

```bash
# einmalig testen
miband-ble-poll --tool band8 --json

# Worker aktivieren (Bridge pollt dann selbst im Hintergrund)
#   /etc/mibandbridge/env:  MBB_BLE_INTERVAL=900
systemctl restart mibandbridge
```

`mibandbridge ble` macht einen einzelnen Poll, `serve --ble-interval 900`
einen Endlos-Poll im Hintergrund.

## B. Home Assistant (HA ist die Quelle)

```bash
mibandbridge ha --url http://homeassistant:8123 --token <LANGZEIT-TOKEN>
```

Schreibt alle `sensor.miband_*` in die SQLite-DB.

## C. MQTT / Gadgetbridge (Android, BLE am Telefon)

Gadgetbridge auf einem Android-Gerät liest das Band direkt, die Bridge
nimmt die Werte per JSON/MQTT an:

```bash
curl -H "X-Token: $TOKEN" -H 'Content-Type: application/json' \
     -d '{"device":"band9","steps":8123,"heart_rate":62}' \
     http://localhost:8790/api/ingest
```

## D. Cloud-Export (nur wenn BLE nicht geht)

`shkyyy18/mi_fitness_data_bridge` o. ä. — braucht `user_id` +
`passToken` aus der Mi-Fitness-App (iOS: aufwendig). Bridge zieht das per
`POST /api/sync`. **Das ist der einzige Weg, bei dem Daten die Cloud
berühren.**

## Warum nicht direkt im LXC ohne Adapter?

Ein LXC hat keinen Funkchip. BLE braucht Hardware in Band-Nähe — entweder
der Proxmox-Host (USB-Dongle) oder ein ESP32 als BLE-Proxy (ESPHome), den
Home Assistant pollen kann.