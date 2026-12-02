# Konto verbinden

Die Bridge kann sich **selbst** bei Mi Fitness anmelden — du brauchst kein
Token mehr von Hand zu kopieren.

## Weg A: Anmeldung in der App (empfohlen)

**Quellen → Weg 2 → E-Mail/Telefon + Passwort → Anmelden**

1. Xiaomi schickt einen **6-stelligen Code per E-Mail**.
2. Code in das Feld eintragen → **Code bestätigen**.
3. Die Bridge speichert `user_id`, `ssecurity`, `service_token` und den
   `passToken` in `/etc/mibandbridge/secrets.json` (Modus 600).
4. Der Cloud-Sync läuft danach automatisch alle 15 Minuten.

Der `passToken` erlaubt **stille Erneuerung**: läuft der `serviceToken` ab,
holt die Bridge ohne neue 2FA einen frischen. Erst wenn auch der `passToken`
abläuft (typisch nach Wochen/Monaten), ist eine neue Anmeldung nötig.

Wenn Xiaomi ein **Captcha** verlangt, zeigt die Bridge das an; das Captcha-Bild
liegt dann auf `account.xiaomi.com`.

## Weg B: Token von Hand (Fallback)

Nur nötig, wenn der Konto-Login nicht durchkommt.

1. `https://account.xiaomi.com/pass/serviceLogin?sid=miothealth&_json=true`
   im Browser öffnen und anmelden.
2. Devtools → Cookies von `account.xiaomi.com`:

   | Cookie | sieht aus wie |
   |---|---|
   | `userId` | `1234567890` |
   | `passToken` | `V1:abc…` |

3. In `/etc/mibandbridge/secrets.json` eintragen:

   ```json
   {"user_id": "1234567890", "pass_token": "V1:..."}
   ```

4. Neustart: `systemctl restart mibandbridge`

> Der Login läuft über `sid=miothealth` — denselben Dienst nutzt die
> Mi-Fitness-App. Der `huami-token` aus der Gadgetbridge-Welt liefert
> dagegen den **BLE-Schlüssel**, nicht dieses Token.

## Region

Standard ist `de`. Andere Regionen (Konto-abhängig): `us`, `sg`, `cn`, `ru`, `i2`.

```bash
pct exec 116 -- python3 - <<'PY'
import sqlite3
c = sqlite3.connect("/var/lib/mibandbridge/mibandbridge.db")
c.execute("INSERT INTO config(key,value) VALUES('cloud_region','de') "
          "ON CONFLICT(key) DO UPDATE SET value='de'")
c.commit()
PY
```

## Wenn der Login nicht klappt

Die Bridge gibt die **komplette Kette** aus: Xiaomi-Code, Beschreibung und
Body. Häufig:

| Code | Bedeutung |
|---|---|
| 70016 | falsches Passwort / Konto unbekannt |
| 87001 | Captcha nötig (wird angezeigt) |
| 70017 | zu viele Versuche, später erneut |

Als Alternative bleibt die gepflegte HA-Integration
[MiFitnessHass](https://github.com/batareya16/MiFitnessHass) — derselbe Flow,
aber als fertige Integration.

## Weg C: ganz ohne Cloud

**BLE** (`docs/QUELLEN.md`) braucht keinen Cloud-Zugang, sondern einen
Bluetooth-Adapter am Proxmox-Host und den `encrypt_key` aus `huami-token`.
