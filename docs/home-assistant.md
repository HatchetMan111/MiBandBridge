# Home Assistant anbindung

## Empfohlen: MQTT mit Discovery (Dauerbetrieb)

Der Installer startet einen zweiten Service, sobald ein Broker bekannt ist:

```bash
MBB_MQTT_HOST=192.168.178.x MBB_CT_ID=116 \
  bash -c "$(wget -qLO - https://raw.githubusercontent.com/HatchetMan111/MiBandBridge/main/install/mibandbridge.sh)"
```

Danach legt Home Assistant die Sensoren selbst an
(`homeassistant/sensor/miband_<metrik>/config`), inklusive `device_class`,
`state_class` und Geräte-Zuordnung. Keine YAML nötig.

Sensoren: `sensor.miband_steps`, `_distance`, `_calories`, `_heart_rate`,
`_resting_heart_rate`, `_spo2`, `_stress`, `_sleep_total`, `_sleep_deep`,
`_sleep_light`, `_sleep_rem`, `_sleep_awake`, `_battery`, `_weight`.

## Aktualisierungsintervalle

| Größe | Default | wo |
|---|---|---|
| Cloud-Sync (Mi Fitness) | 900 s = 15 min | `MBB_CLOUD_INTERVAL` |
| BLE-Poll | 900 s = 15 min | `MBB_BLE_INTERVAL` |
| MQTT-Publish | 300 s = 5 min | `--interval` im mqtt-Service |

Für Aktivitätstracking älterer Menschen sind 15 min Cloud / 5 min MQTT ein
guter Kompromiss: Schritte und Schlaf sind Tageswerte, die sich in der Cloud
ohnehin nur in Blöcken ändern. Ein kürzeres Intervall bringt keine genaueren
Werte, kostet aber Akku und API-Last.

## Inaktivität / Auffälligkeiten (Automation)

```yaml
- id: miband_inaktiv
  alias: "MiBand: keine Bewegung seit 3 h"
  trigger:
    - platform: state
      entity_id: sensor.miband_steps
      to: "0"
      for: "03:00:00"
  action:
    - service: notify.mobile_app_phil
      data:
        message: "Band zeigt seit 3 h keine Schritte."
```

```yaml
- id: miband_akku
  alias: "MiBand: Akku laden"
  trigger:
    - platform: numeric_state
      entity_id: sensor.miband_battery
      below: 20
  action:
    - service: notify.mobile_app_phil
      data: { message: "Mi-Band-Akku bei {{ states('sensor.miband_battery') }} %" }
```

```yaml
- id: miband_ruhepuls
  alias: "MiBand: Ruhepuls auffaellig"
  trigger:
    - platform: numeric_state
      entity_id: sensor.miband_resting_heart_rate
      above: 100
  action:
    - service: notify.mobile_app_phil
      data: { message: "Ruhepuls hoch: {{ states('sensor.miband_resting_heart_rate') }} bpm" }
```

Wichtig: Das Band 9 hat **keine Sturzerkennung**. Für sowas braucht es eine
separate Hardware (z. B. Notruf-Uhr) — die Bridge kann nur das melden, was das
Band aufzeichnet.

## MQTT selbst nachschauen

```bash
pct exec 116 -- journalctl -u mibandbridge-mqtt -n 50
mosquitto_sub -h <broker> -t 'miband/#' -v
```

## Variante 1: Werte aus HA lesen (HA ist die Quelle)

```bash
mibandbridge ha --url http://homeassistant.local:8123 --token <LANGZEIT-TOKEN>
```

Alle Sensoren mit Präfix `miband_` (einstellbar) landen in der SQLite-DB.
Beispiel-`customize.yaml` / Template-Sensoren, die du vorher in HA anlegst:

```yaml
template:
  - sensor:
      - name: "MiBand Schritte"
        state: "{{ states('sensor.mi_bandschritte') | int(0) }}"
```

## Variante 2: Werte nach HA schicken (Bridge ist die Quelle)

`POST /api/publish` bzw.

```bash
mibandbridge publish --url http://homeassistant.local:8123 --token <TOKEN>
```

Das erzeugt ein Custom-Event `mibandbridge_ingest`:

```json
{"device": "mi-band",
 "samples": [{"metric": "steps", "value": 8123}, {"metric": "heart_rate", "value": 62}]}
```

Automation in HA (`automations.yaml`):

```yaml
- id: mibandbridge_ingest
  alias: "MiBandBridge übernehmen"
  trigger:
    - platform: event
      event_type: mibandbridge_ingest
  action:
    - variables:
        samples: "{{ trigger.event.data.samples }}"
    - repeat:
        for_each: "{{ samples }}"
        sequence:
          - service: input_number.set_value
            target:
              entity_id: >
                {{ 'input_number.miband_' ~ repeat.item.metric }}
            data:
              value: "{{ repeat.item.value | float(0) }}"
```

Dazu pro Metrik ein `input_number` (min 0, max 100000, step 1) anlegen — oder
du nimmst `mqtt.publish`, falls du MQTT in HA hast, und bauchst die Sensoren
per MQTT-Discovery.

## Variante 3: MQTT-Discovery (empfohlen, wenn MQTT vorhanden)

Die Bridge kann per Skript aufbereiten:

```bash
# Beispiel: Tagessummen als MQTT-Discovery-Topics
mibandbridge summary | jq -r 'to_entries[] | select(.key|endswith("__ts")|not)
  | "\(.key) \(.value)"' | while read -r k v; do
    mosquitto_pub -h <broker> -t "homeassistant/sensor/miband/$k/state" -m "$v"
  done
```

`device_class` und `state_class` je Metrik setzen (steps: total_increasing,
heart_rate: measurement, sleep_*: total_increasing).

## Token anlegen

HA → Profil → Sicherheit → Langzeit-Token erzeugen. Nie in Repos schreiben;
in der Bridge als Umgebungsvariable `MIBANDBRIDGE_TOKEN` bzw. im HA-Automation
als `secrets.yaml`-Eintrag.