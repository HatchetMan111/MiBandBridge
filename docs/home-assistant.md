# Home Assistant anbinden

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