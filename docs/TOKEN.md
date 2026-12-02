# Woher kommen `user_id` und `passToken`?

Die Bridge liest die Mi-Fitness-**Cloud**. Dafür braucht sie zwei Werte aus
deinem Xiaomi-Konto. Beides sind **keine Passwörter**, aber sie wirken wie ein
Zugangsschlüssel: wer sie hat, kann die Cloud-Daten lesen. Also nur lokal
speichern, nie in Chats, Issues oder Repos posten.

## Was ist was?

| Wert | Was es ist | Wo es herkommt |
|---|---|---|
| `user_id` | deine numerische Xiaomi-Konto-ID (10–11 Ziffern) | Cookie `userId` nach dem Login |
| `passToken` | langlebiges Refresh-Token deiner Konto-Session | Cookie `passToken` nach dem Login |

Der `passToken` ist das, was die Mi-Fitness-App selbst benutzt, um ohne neues
Passwort an neue `serviceToken` zu kommen.

## Weg A (empfohlen, kein Token-Gefummel): Browser-Cookie

Funktioniert auf dem Rechner, unabhängig davon, ob du iPhone oder Android hast.

1. **Firefox oder Chrome**, am besten im privaten Fenster, öffnen:
   `https://account.xiaomi.com/pass/serviceLogin?sid=miothealth&_json=true`
2. Mit **demselben Konto** anmelden, das die Mi-Fitness-App nutzt
   (E-Mail/Telefon + Passwort, ggf. 2FA-Code).
3. Nach dem Login erscheint eine JSON-Seite (`&&&START&&&{...}`) — das ist ok.
4. Entwicklertools öffnen:
   - **Firefox:** `F12` → *Speicher* → *Cookies* → `https://account.xiaomi.com`
   - **Chrome:** `F12` → *Application* → *Cookies* → `https://account.xiaomi.com`
5. Diese zwei Cookies kopieren:

   | Cookie-Name | sieht aus wie |
   |---|---|
   | `userId` | `1234567890` |
   | `passToken` | `V1:abc...` (langer String, oft mit `V1:` davor) |

6. In MiBandBridge eintragen: **Quellen → Weg 2 → User ID / Pass Token →
   „Credentials speichern"**. Alternativ direkt in
   `/etc/mibandbridge/secrets.json`:

   ```json
   {"user_id": "1234567890", "pass_token": "V1:..."}
   ```

7. **Cloud-Sync starten**. Wenn 401/403 kommt, ist der Token abgelaufen →
   Schritte 1–5 wiederholen.

> Hinweis: Der Login über `sid=miothealth` ist derselbe Dienst, den die
> Mi-Fitness-App nutzt. Deshalb funktioniert der daraus entstehende Cookie.

## Weg B: Android-Gerät, App-Daten

Wer ein Android-Telefon mit Mi Fitness hat, kommt ohne Browser dran:

- Mi Fitness ist eine React-Native-App; der `passToken` liegt in den
  App-Daten (SharedPreferences / Keychain-Äquivalent).
- **Ohne Root** praktikabel: `adb backup` der App, Backup entpacken, nach
  `passToken` suchen. (`adb backup -f mifit.ab com.xiaomi.hm.health`)
- **Mit Root**: `/data/data/com.xiaomi.hm.health/` durchsuchen.

Das ist der Weg, den Export-Tools wie `mi_fitness_data_bridge` erwarten.

## Weg C: iPhone

iOS kapselt App-Daten streng. Praktikabel ist:

- **Weg A im Safari** auf dem iPhone (gleiche Apple-ID/ gleiches Xiaomi-Konto):
  Login auf `account.xiaomi.com`, dann gibt es den Cookie aber nur im Browser,
  nicht in der App — für die Bridge reicht er trotzdem.
- Oder: iCloud-/iTunes-Backup auf dem Rechner, Backup mit einem
  Backup-Browser öffnen, in den App-Daten von *Mi Fitness* nach `passToken`
  suchen.
- `huami-token` (bekannt aus der Gadgetbridge-Welt) liefert **Band-Bluetooth-
  Schlüssel**, nicht den Cloud-`passToken` — nicht verwechseln.

## Ehrliche Einordnung

Der Cloud-Weg ist der **fragilste** Teil des Projekts: Xiaomi ändert die
Huami-/Mi-Health-API regelmäßig, und die in der Bridge hinterlegten Endpunkte
sind Best-Effort. Für den produktiven Einsatz gibt es eine ausgereifte,
MIT-lizenzierte Referenz:

- **[batareya16/MiFitnessHass](https://github.com/batareya16/MiFitnessHass)** —
  HA-Integration, loggt mit **Benutzername + Passwort + 2FA** ein, holt sich
  den `passToken` selbst und liest `https://{region}.hlth.io.mi.com/...`.
  Damit brauchst du gar keinen Token von Hand.

Für Aktivitätstracking Älterer ist die Kombination sinnvoll:
**MiFitnessHass** für die Cloud-Daten (stabil, gepflegt) und **MiBandBridge**
für die lokale Ablage, BLE und MQTT/HA-Anbindung. Beide können parallel laufen.

## Wenn du den Token lieber gar nicht willst

Dann bleibt **Weg 1: BLE**. Der braucht keinen Cloud-Token, sondern einen
Bluetooth-Adapter am Proxmox-Host und den `encrypt_key` (16 Byte) aus
`huami-token`. Siehe `docs/QUELLEN.md`.