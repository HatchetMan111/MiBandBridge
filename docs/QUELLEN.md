# Datenquellen — drei Wege, wie die Werte aufs Band/ins Band kommen

## A. Mi-Fitness-Cloud (der Weg für iOS-Nutzer)

Das Band synchronisiert mit der Mi-Fitness-App auf dem iPhone. Die App schiebt
die Daten in die Mi-Cloud. Von dort holst du sie mit einem Export-Werkzeug:

| Werkzeug | Sprache | Was es liefert |
|---|---|---|
| [shkyyy18/mi_fitness_data_bridge](https://github.com/shkyyy18/mi_fitness_data_bridge) | Python | SQLite/CSV/JSON, lokale MCP-Abfrage |
| [rolandsz/Mi-Fit-and-Zepp-workout-exporter](https://github.com/rolandsz/Mi-Fit-and-Zepp-workout-exporter) | Python | Workout-Export (GPX/TCX) |
| [RobertWojtowicz/export2garmin](https://github.com/RobertWojtowicz/export2garmin) | Python | Mi-Scale/Omron -> Garmin |

Voraussetzung: `user_id` + `passToken` aus der Mi-Fitness-App. Die liegen in
der App-Umgebung; unter iOS ist das Auslesen aufwendiger als unter Android
(Android: App-Daten/log). Ohne diese zwei Werte geht der Cloud-Weg nicht.

Anbindung an die Bridge:

```bash
# Export-Werkzeug als "mi-fitness-export" in den PATH legen, dann:
curl -H "X-Token: $TOKEN" -X POST http://localhost:8790/api/sync
```

Das Werkzeug muss auf stdout ein JSON liefern:

```json
{"device":"AA:BB:CC:DD:EE:FF","model":"Xiaomi Smart Band 9","battery":74,
 "samples":[{"metric":"steps","value":8123,"ts":"2026-12-02T08:00:00Z"}]}
```

## B. Home Assistant (wenn dort schon Sensoren liegen)

```bash
mibandbridge ha --url http://homeassistant:8123 --token <HA-TOKEN> --prefix miband_
```

Liest alle `sensor.miband_*` und schreibt sie in die SQLite-DB. Damit kannst
du bestehende Xiaomi-Integrationen (z. B. Mi Home) als Quelle nutzen.

## C. MQTT / Gadgetbridge (Android, ohne Cloud)

Gadgetbridge (AGPLv3, Codeberg) läuft auf einem **Android-Gerät** und kann das
Band direkt per BLE auslesen. Für Band 8/9/10 braucht es einen Auth-Key aus den
Mi-Fitness-Servern:

```bash
pip install huami-token
huami-token --method xiaomi --email <mail> --password <pw> --bt_keys
# -> MAC + Key, im Band "Mit neuem Telefon verbinden", Key in Gadgetbridge
```

Die Gadgetbridge-Daten (Schritte, HF, Schlaf) dann per MQTT oder JSON an die
Bridge:

```bash
curl -H "X-Token: $TOKEN" -H 'Content-Type: application/json' \
     -d '{"device":"band9","steps":8123,"heart_rate":62,"battery":74}' \
     http://localhost:8790/api/ingest
```

## Warum kein BLE direkt im LXC?

BLE braucht einen Funk-Adapter in Reichweite des Bands. Ein LXC hat keinen.
Optionen wären ein ESP32 als BLE-Prox (ESPHome) im Schlafzimmer — dann kann
Home Assistant direkt per BLE pollen. Das ist aber ein Hardware-Schritt und
nicht Teil der Bridge.