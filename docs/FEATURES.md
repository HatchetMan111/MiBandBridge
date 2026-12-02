# Feature-Vorschläge: Aktivitätstracking älterer Menschen

Priorisiert nach Nutzen pro Aufwand. Stand 2026-12-02, Basis ist die laufende Bridge (CT 116).

## Stufe 1 — sofort sinnvoll, kleiner Aufwand

| Feature | Nutzen | Aufwand |
|---|---|---|
| **Inaktivitäts-Automation** (keine Schritte seit 3 h) | fällt auf, wenn jemand den Tag nicht bewegt | HA-YAML, steht schon in `docs/home-assistant.md` |
| **Akku-Warnung < 20 %** | Band wird sonst vergessen zu laden | HA-YAML, fertig dokumentiert |
| **Ruhepuls-Auffälligkeit** (> 100 oder Anstieg ggü. 7-Tage-Mittel) | Frühindikator | HA-YAML + Template-Sensor |
| **Schlaf-Kennzahlen** (Gesamt, Tief, REM, Wach) | Erholung, Nykturie, Schmerz | vorhanden, nur Karte bauen |
| **Wochen-/Monats-Trend statt Tageswert** | Tageswerte schwanken, Trends sind aussagekräftig | HA-Template `statistics` |
| **Lovelace-Karte „Tagesübersicht"** | Angehörige sehen alles auf einen Blick | Dashboard-YAML |

## Stufe 2 — klarer Mehrwert, mittlerer Aufwand

| Feature | Nutzen | Aufwand |
|---|---|---|
| **Angehörigen-Zugriff ohne HA-Account** (Read-only-Link) | Familie schaut ohne technisches Setup | kleiner Web-View + Token |
| **Push-Briefing täglich 8:00** („3.412 Schritte, 7 h 10 Schlaf, Ruhepuls 62") | reduziert „musste schauen" | HA-Automation + Notify |
| **Abweichungs-Alarm** (Schritte > 50 % unter 7-Tage-Mittel) | erkennt schleichende Veränderung | Template-Sensor + `statistics` |
| **Schlaf-Rhythmus-Analyse** (Einschlaf-/Aufwachzeit, Streuung) | Anhalt für Tagesmüdigkeit | Auswertung über Rohdaten |
| **Export als PDF/CSV für Arztbesuche** | Hausarzt hat Verlauf statt Momentaufnahme | Report im Backend |
| **Pflege-Dokumentation** (täglicher Kurzbericht speichern) | Verlauf, Streitfällen vorbeugen | kleine Tabelle + UI |

## Stufe 3 — Hardware nötig, hoher Nutzen

| Feature | Nutzen | Hinweis |
|---|---|---|
| **Sturzerkennung** | das Band 9 kann das **nicht** | separate Notruf-Uhr (z. B. mit Sturzsensor) oder Presence-Sensorik |
| **WLAN-Anwesenheit** statt Band | „ist die Person zu Hause?" | HA `device_tracker` über Router |
| **Bewegungsmelder/Bett-Sensor** | nächtliche Aktivität unabhängig vom Band | Zigbee-Sensor, ~20 € |
| **Trage-Erkennung** (Band getragen ja/nein) | sonst sind 0 Schritte irreführend | Band 9 meldet Tragezustand, muss ausgewertet werden |
| **Sprechen/Tür/Fernbedienung** als Aktivitätssignal | wenn Band abgelegt wird | HA-Automationen |

## Was ich konkret als Nächstes bauen würde

1. **Trage-Erkennung + Datenqualitäts-Flag** — „0 Schritte" ist nur aussagekräftig, wenn das Band getragen wurde. Ohne das Flag sind Fehlalarme vorprogrammiert.
2. **7-Tage-Baseline mit Abweichung** — nicht der absolute Wert ist auffällig, sondern die Abweichung vom eigenen Mittel.
3. **Tägliches Briefing als Push** — nimmt Angehörigen das aktive Nachschauen ab.
4. **Read-only-Ansicht für Angehörige** — ohne HA-Konto, mit Token, nur Lesen.

## Datenschutz

Gesundheitsdaten (Schlaf, Puls, Gewicht) sind besonders sensibel. Alles bleibt im LXC, aber: Token schützt `/api/*` und steckt im ausgelieferten `index.html`. Bevor ein Read-only-Link für Angehörige rausgeht, sollte der Token aus der UI-Shell gelöst und echtes Auth davorgeschaltet werden.