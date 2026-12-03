"""Cloud-Anbindung: Login mit Konto + 2FA, Datenabruf, Sync in den Store.

Zwei Betriebsarten:
  A) Konto-Login (empfohlen) - E-Mail + Passwort + 2FA-Code, Token werden
     automatisch geholt und fuer die stille Erneuerung gespeichert.
  B) Token-Eingabe - vorhandener user_id/passToken (Fallback).
"""

from __future__ import annotations

import json
import logging
import os
import threading
from dataclasses import dataclass
from pathlib import Path

from .mifitness import (
    DEFAULT_REGION,
    CaptchaRequired,
    CloudApiError,
    CloudAuthError,
    Credentials,
    Http,
    Login,
    MiFitnessApi,
    TwoFactorRequired,
    exchange_pass_token,
    normalize_items,
)
from .store import Store, utcnow

log = logging.getLogger("mibandbridge.cloud")

CloudError = CloudAuthError  # alter Name bleibt gueltig


# --------------------------------------------------------------------------
# Secrets
# --------------------------------------------------------------------------

def _secrets_path() -> Path:
    return Path(os.environ.get("MBB_SECRETS", "/etc/mibandbridge/secrets.json"))


def load_secrets() -> dict:
    p = _secrets_path()
    if not p.is_file():
        return {}
    try:
        return json.loads(p.read_text())
    except json.JSONDecodeError as e:
        raise CloudAuthError(f"secrets.json ist kein gueltiges JSON: {p}: {e}") from e


def save_secrets(data: dict) -> None:
    p = _secrets_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    os.chmod(p, 0o600)


def credentials(store: Store | None = None) -> Credentials:
    """Credentials aus secrets.json (+ config fuer Region/Watermark)."""
    s = load_secrets()
    region = (s.get("region") or (store.get_config("cloud_region") if store else None)
              or DEFAULT_REGION)
    c = Credentials(
        user_id=str(s.get("user_id") or ""),
        c_user_id=str(s.get("c_user_id") or ""),
        ssecurity=str(s.get("ssecurity") or ""),
        service_token=str(s.get("service_token") or ""),
        pass_token=str(s.get("pass_token") or ""),
        region=region,
        watermark=int(s.get("watermark") or 0),
        phone_id=str(s.get("phone_id") or ""),
    )
    if not c.user_id:
        raise CloudAuthError(
            "Noch kein Mi-Fitness-Konto verbunden. In der App: Quellen → "
            "Weg 2 → E-Mail + Passwort → Anmelden (2FA-Code kommt per Mail). "
            "Alternativ Weg 1 (BLE) oder Token-Eingabe.")
    if not (c.service_token or c.pass_token):
        raise CloudAuthError(
            "Konto bekannt, aber kein Token. Bitte neu anmelden "
            "(Quellen → Weg 2 → Anmelden).")
    return c


# --------------------------------------------------------------------------
# Login-Sitzung
# --------------------------------------------------------------------------

@dataclass
class _Session:
    login: Login | None = None
    stage: str = "idle"          # idle | 2fa | captcha | done | error
    message: str = ""
    username: str = ""
    password: str = ""


_state = _Session()
_lock = threading.Lock()


def login_state() -> dict:
    with _lock:
        return {
            "stage": _state.stage,
            "message": _state.message,
            "username": _state.username,
            "needs_code": _state.stage == "2fa",
            "needs_captcha": _state.stage == "captcha",
        }


def _persist(creds: Credentials, store: Store | None) -> None:
    data = load_secrets()
    data.update({k: v for k, v in creds.as_secrets().items() if v is not None})
    data.pop("watermark", None)  # Watermark separat fuehren
    save_secrets(data)
    if store and creds.user_id:
        store.set_config("cloud_user_id", creds.user_id)
    with _lock:
        _state.stage = "done"
        _state.message = "angemeldet"
        _state.login = None
        _state.password = ""


def start_login(store: Store | None, username: str, password: str,
                captcha: str | None = None) -> dict:
    """Login starten. Rueckgabe meldet, ob 2FA/Captcha noetig ist."""
    region = (store.get_config("cloud_region") if store else None) or DEFAULT_REGION
    with _lock:
        # Immer frisch starten: eine abgelaufene Session aus einem Fehlversuch
        # wuerde sonst weiterverwendet und jeder neue Code scheitert.
        if _state.login is None or _state.stage in ("error", "idle", "done", "starting"):
            _state.login = Login(region)
            _state.stage = "starting"
        sess = _state.login
    sess.region = region
    try:
        creds = sess.start(username, password, captcha=captcha)
    except TwoFactorRequired:
        try:
            sess.send_email_code()
        except CloudAuthError as e:
            log.error("E-Mail-Code konnte nicht angefordert werden: %s", e)
            with _lock:
                _state.stage = "error"
                _state.message = f"Code-Versand fehlgeschlagen: {e}"
                _state.login = None
            raise
        with _lock:
            _state.stage = "2fa"
            _state.username = username
            _state.password = password
            _state.message = "Code per E-Mail verschickt"
        log.info("2FA erforderlich, Code angefordert fuer %s", username)
        return login_state()
    except CaptchaRequired as e:
        with _lock:
            _state.stage = "captcha"
            _state.username = username
            _state.password = password
            _state.message = e.captcha_url
        return login_state()

    _persist(creds, store)
    log.info("Login erfolgreich: user_id=%s region=%s", creds.user_id, creds.region)
    return login_state()


def submit_code(store: Store | None, code: str) -> dict:
    with _lock:
        sess = _state.login
    if sess is None:
        raise CloudAuthError("keine laufende Anmeldung - bitte neu starten")
    try:
        creds = sess.verify_email_code(code)
    except CloudAuthError as e:
        detail = str(e)
        log.error("2FA-Code abgelehnt:\n%s", detail)
        try:
            store.log("cloud", f"2FA-Code: {detail[:400]}") if store else None
        except Exception:  # noqa: BLE001
            pass
        with _lock:
            _state.stage = "error"
            _state.message = detail[:500]
            _state.login = None      # naechster Versuch startet sauber
        raise
    _persist(creds, store)
    return login_state()


def submit_captcha(store: Store | None, code: str) -> dict:
    with _lock:
        username = _state.username
        password = _state.password
    if not username:
        raise CloudAuthError("keine laufende Anmeldung - bitte neu starten")
    return start_login(store, username, password, captcha=code)


def resend_code(store: Store | None = None) -> dict:
    """2FA-Code erneut anfordern (gleiche Session)."""
    with _lock:
        sess = _state.login
        stage = _state.stage
    if sess is None or stage != "2fa":
        raise CloudAuthError(
            "Keine offene 2FA-Anmeldung (evtl. durch Neustart verloren). "
            "Bitte E-Mail und Passwort erneut eingeben.")
    sess.send_email_code()
    with _lock:
        _state.message = "Code erneut verschickt"
    return login_state()


def logout() -> None:
    """Tokens loeschen, Konto-Zuordnung bleibt sichtbar."""
    data = load_secrets()
    for key in ("ssecurity", "service_token", "pass_token"):
        data.pop(key, None)
    save_secrets(data)
    with _lock:
        _state.stage = "idle"
        _state.message = "abgemeldet"
        _state.login = None
        _state.password = ""


# --------------------------------------------------------------------------
# Sync
# --------------------------------------------------------------------------

def _refresh(creds: Credentials) -> Credentials:
    """serviceToken per passToken erneuern (ohne 2FA)."""
    if not creds.pass_token or not creds.user_id:
        raise CloudAuthError("kein passToken fuer stille Erneuerung vorhanden")
    res = exchange_pass_token(Http(), creds.user_id, creds.pass_token,
                              region=creds.region)
    if not res.get("ssecurity") or not res.get("service_token"):
        raise CloudAuthError("Token-Erneuerung fehlgeschlagen - bitte neu anmelden")
    creds.ssecurity = res["ssecurity"]
    creds.service_token = res["service_token"]
    creds.c_user_id = res.get("c_user_id") or creds.c_user_id
    return creds


def sync(store: Store, *, max_pages: int = 8) -> int:
    """Cloud -> normalisierte Samples -> Store. Merkt sich den Watermark."""
    from .adapters import ingest_mi_fitness

    creds = credentials(store)
    wm = creds.watermark or int(store.get_config("cloud_watermark") or 0)
    api = MiFitnessApi(creds)
    try:
        items, new_wm = api.fetch_since(wm, max_pages=max_pages)
    except CloudAuthError:
        creds = _refresh(creds)
        data = load_secrets()
        data.update(creds.as_secrets())
        data["watermark"] = load_secrets().get("watermark", wm)  # nicht auf 0 zuruecksetzen
        save_secrets(data)
        api = MiFitnessApi(creds)
        items, new_wm = api.fetch_since(wm, max_pages=max_pages)

    samples = normalize_items(items)
    payload = {
        "device": f"mi-fitness-{creds.user_id[-4:]}" if creds.user_id else "mi-fitness",
        "model": "Mi Fitness (Cloud)",
        "samples": samples,
    }
    n = ingest_mi_fitness(store, payload)

    data = load_secrets()
    data["watermark"] = new_wm
    save_secrets(data)
    store.set_config("cloud_watermark", str(new_wm))
    store.set_config("last_cloud_sync", utcnow())
    store.log("cloud", f"{n} Messwerte, {len(items)} Roh-Items, watermark {new_wm}")
    log.info("Cloud-Sync: %s Messwerte aus %s Roh-Items", n, len(items))
    return n


def run_forever(store: Store, *, interval: float = 900.0) -> None:
    """Endlos-Sync im Hintergrund. Fehler werden geloggt, nicht geworfen."""
    import time

    while True:
        try:
            n = sync(store)
            log.info("Cloud-Worker: %s Messwerte", n)
        except (CloudAuthError, CloudApiError) as e:
            store.log("cloud", f"Worker: {e}")
            log.warning("Cloud-Worker fehlgeschlagen:\n%s", e)
        except Exception as e:  # noqa: BLE001 - Worker darf nie sterben
            store.log("cloud", f"Worker unerwartet: {e}")
            log.exception("Cloud-Worker unerwartet fehlgeschlagen")
        time.sleep(interval)
