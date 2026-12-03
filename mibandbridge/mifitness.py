"""Mi-Fitness-Cloud: Login mit Konto + 2FA und signierte API-Abfragen.

Reine Standardbibliothek - kein requests, kein pycryptodome. Nachgebaut nach dem
verifizierten Flow aus batareya16/MiFitnessHass (MIT):

  Login
    1. GET  account.xiaomi.com/pass/serviceLogin?sid=miothealth  -> _sign
    2. POST .../pass/serviceLoginAuth2  (md5-Passwort)          -> ssecurity/passToken
    3a. ohne 2FA: location folgen -> serviceToken-Cookie
    3b. mit 2FA: notificationUrl -> E-Mail-Ticket -> Code -> verifyEmail
        -> Auth2/end (extension-pragma: ssecurity) -> STS -> serviceToken

  Daten
    GET https://{region}.hlth.io.mi.com/app/v1/data/get_fitness_data_by_watermark
    Parameter RC4-verschluesselt + SHA1-signiert, Antwort RC4-verschluesselt.

Der passToken wird gespeichert und erlaubt spaeter stille Token-Erneuerung ohne
2FA (siehe refresh()).
"""

from __future__ import annotations

import base64
import hashlib
import http.cookiejar
import json
import logging
import os
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone

log = logging.getLogger("mibandbridge.mifitness")

ACCOUNT = "https://account.xiaomi.com"
STS_HEALTH = "https://sts-hlth.io.mi.com/healthapp/sts"
DEFAULT_REGION = os.environ.get("MBB_CLOUD_REGION", "de")
REGIONS = ["de", "us", "sg", "cn", "ru", "i2"]

# Metric-Keys der Cloud (const.py der Referenz)
KEY_STEPS = "steps"
KEY_HEART_RATE = "heart_rate"
KEY_RESTING_HEART_RATE = "resting_heart_rate"
KEY_SLEEP = "sleep"
KEY_CALORIES = "calories"
KEY_WEIGHT = "weight"
KEY_SPO2 = "spo2"
KEY_VITALITY = "vitality"
KEY_VALID_STAND = "valid_stand"

# Die Cloud liefert je nach Konto/Region andere Key-Namen. Bekannte Aliase
# werden auf die Bridge-Metrik abgebildet; Unbekanntes wird verworfen.
KEY_ALIASES = {
    "single_heart_rate": KEY_HEART_RATE,
    "heart_rate": KEY_HEART_RATE,
    "auto_heart_rate": KEY_HEART_RATE,
    "resting_heart_rate": KEY_RESTING_HEART_RATE,
    "single_heart_rate_resting": KEY_RESTING_HEART_RATE,
    "sleep": KEY_SLEEP,
    "sleep_v2": KEY_SLEEP,
    "steps": KEY_STEPS,
    "daily_steps": KEY_STEPS,
    "calories": KEY_CALORIES,
    "weight": KEY_WEIGHT,
    "spo2": KEY_SPO2,
    "single_spo2": KEY_SPO2,
    "vitality": KEY_VITALITY,
    "valid_stand": KEY_VALID_STAND,
    "abnormal_heart_rate": KEY_HEART_RATE,
}

# Ein Startpunkt ~30 Tage vor 2026-05-30; Xiaomi-Watermarks sind global
# fortlaufend (~78 Mrd./Tag). Zu klein = riesiger Erst-Sync.
# 0 = alles ab Anfang; der Sync deckelt ueber max_pages und merkt sich den
# Watermark, danach laeuft er inkrementell. Ein zu hoher Default (frueher
# 157_500_000_000_000 ~ 2026-05) hat bei neuen Konten 0 Items geliefert.
DEFAULT_START_WATERMARK = 0

_UA = "Android-14-3.55.0i-samsung-SM-F721B-{a}-{b}"


class CloudAuthError(RuntimeError):
    """Login/Token-Problem - mit vollstaendiger Kette."""


class CloudApiError(RuntimeError):
    """API-Fehler (HTTP, Code, Entschluesselung)."""


class TwoFactorRequired(Exception):
    """2FA per E-Mail noetig; Code muss nachgereicht werden."""

    def __init__(self, notification_url: str, context: str):
        super().__init__("E-Mail-Code erforderlich")
        self.notification_url = notification_url
        self.context = context


class CaptchaRequired(Exception):
    """Captcha noetig; Bild-URL und Signatur fuer den naechsten Versuch."""

    def __init__(self, captcha_url: str, sign: str):
        super().__init__("Captcha erforderlich")
        self.captcha_url = captcha_url
        self.sign = sign


# --------------------------------------------------------------------------
# Krypto (pure Python)
# --------------------------------------------------------------------------

def rc4(key: bytes, data: bytes, skip: int = 1024) -> bytes:
    """RC4 wie in der Xiaomi-App: erste 'skip' Bytes verwerfen."""
    S = list(range(256))
    j = 0
    klen = len(key)
    for i in range(256):
        j = (j + S[i] + key[i % klen]) & 0xFF
        S[i], S[j] = S[j], S[i]
    out = bytearray()
    i = j = 0
    total = skip + len(data)
    for n in range(total):
        i = (i + 1) & 0xFF
        j = (j + S[i]) & 0xFF
        S[i], S[j] = S[j], S[i]
        k = S[(S[i] + S[j]) & 0xFF]
        if n >= skip:
            out.append(data[n - skip] ^ k)
    return bytes(out)


def gen_nonce() -> str:
    """8 zufaellige Bytes (int64) + 4 Bytes Minuten seit Epoche -> base64."""
    b = (random.getrandbits(64) - 2**63).to_bytes(8, "big", signed=True)
    b += int(time.time() * 1000 / 60000).to_bytes(4, "big")
    return base64.b64encode(b).decode()


def signed_nonce(ssecurity: str, nonce: str) -> str:
    h = hashlib.sha256()
    h.update(base64.b64decode(ssecurity))
    h.update(base64.b64decode(nonce))
    return base64.b64encode(h.digest()).decode()


def fc4_sign(method: str, url: str, params: dict, security: str) -> str:
    """SHA1(METHOD & /path & k=v & ... & security) -> base64."""
    path = urllib.parse.urlparse(url).path
    parts = [method.upper(), path]
    for k, v in sorted(params.items()):
        parts.append(f"{k}={v}")
    parts.append(security)
    return base64.b64encode(
        hashlib.sha1("&".join(parts).encode()).digest()
    ).decode()


def encrypt_rc4(key_b64: str, text: str) -> str:
    return base64.b64encode(rc4(base64.b64decode(key_b64), text.encode())).decode()


def decrypt_rc4(key_b64: str, payload_b64: str) -> bytes:
    return rc4(base64.b64decode(key_b64), base64.b64decode(payload_b64))


def build_get_params(url: str, data_obj: dict, ssecurity: str) -> tuple[dict, str]:
    """Signierte Query-Parameter fuer einen GET-Request."""
    nonce = gen_nonce()
    snonce = signed_nonce(ssecurity, nonce)
    data_str = json.dumps(data_obj, separators=(",", ":"))

    plain = {"data": data_str}
    rc4_hash = fc4_sign("GET", url, plain, snonce)
    enc_data = encrypt_rc4(snonce, data_str)
    enc_hash = encrypt_rc4(snonce, rc4_hash)

    signature = fc4_sign("GET", url, {"data": enc_data, "rc4_hash__": enc_hash}, snonce)
    return {
        "data": enc_data,
        "rc4_hash__": enc_hash,
        "signature": signature,
        "ssecurity": ssecurity,
        "_nonce": nonce,
    }, snonce


# --------------------------------------------------------------------------
# HTTP-Session (urllib + CookieJar)
# --------------------------------------------------------------------------

def _location(resp: "_Resp") -> str:
    """Location-Header robust lesen (auch relativ) - 3xx wird nicht gefolgt."""
    loc = ""
    try:
        loc = resp.headers.get("Location") or resp.headers.get("location") or ""
    except AttributeError:
        loc = ""
    if loc and not loc.startswith("http"):
        loc = urllib.parse.urljoin(resp.url, loc)
    return loc


def _strip_prefix(text: str) -> str:
    return text.replace("&&&START&&&", "").replace("&&&END&&&", "").strip()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Liefert 3xx als Antwort zurueck, statt ihm zu folgen."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        return None


class Http:
    """Duenne Session mit CookieJar, Redirect-Kontrolle und Fehlerkette."""

    def __init__(self, timeout: float = 20.0):
        self.jar = http.cookiejar.CookieJar()
        cookie = urllib.request.HTTPCookieProcessor(self.jar)
        self.opener = urllib.request.build_opener(cookie)
        # Zweiter Opener, der 302 stehen laesst (fuer die 2FA-Kette: die
        # Location-Header sind dort die eigentliche Information).
        self.opener_noredirect = urllib.request.build_opener(cookie, _NoRedirect())
        self.timeout = timeout
        self.headers = {
            "User-Agent": _UA.format(a=os.urandom(16).hex(), b=os.urandom(16).hex()),
            "Accept": "application/json, text/plain, */*",
        }

    def cookie(self, name: str) -> str:
        for c in self.jar:
            if c.name == name:
                return c.value or ""
        return ""

    def set_cookie(self, name: str, value: str, domain: str) -> None:
        c = http.cookiejar.Cookie(
            version=0, name=name, value=value, port=None, port_specified=False,
            domain=domain, domain_specified=True, domain_initial_dot=domain.startswith("."),
            path="/", path_specified=True, secure=True, expires=None, discard=False,
            comment=None, comment_url=None, rest={}, rfc2109=False)
        self.jar.set_cookie(c)

    def request(self, method: str, url: str, *, params: dict | None = None,
                data: dict | None = None, json_body: bool = False,
                follow: bool = True, extra_headers: dict | None = None):
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
        body = None
        headers = dict(self.headers)
        if data is not None:
            if json_body:
                body = json.dumps(data).encode()
                headers["Content-Type"] = "application/json"
            else:
                body = urllib.parse.urlencode(data).encode()
                headers["Content-Type"] = "application/x-www-form-urlencoded"
        if extra_headers:
            headers.update(extra_headers)
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        opener = self.opener if follow else self.opener_noredirect
        try:
            with opener.open(req, timeout=self.timeout) as r:
                text = r.read().decode("utf-8", "replace")
                return _Resp(r.status, r.headers, text, r.geturl())
        except urllib.error.HTTPError as e:
            text = ""
            try:
                text = e.read().decode("utf-8", "replace")
            except Exception:  # noqa: BLE001
                text = "<Body nicht lesbar>"
            return _Resp(e.code, e.headers or {}, text, url)
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise CloudAuthError(
                f"Verbindung fehlgeschlagen: {method} {url}\n"
                f"  Ursache: {e.__class__.__name__}: {e}"
            ) from e


@dataclass
class _Resp:
    status: int
    headers: object
    text: str
    url: str

    def json(self) -> dict:
        try:
            return json.loads(_strip_prefix(self.text))
        except json.JSONDecodeError:
            return {}


# --------------------------------------------------------------------------
# Login
# --------------------------------------------------------------------------

@dataclass
class Credentials:
    user_id: str = ""
    c_user_id: str = ""
    ssecurity: str = ""
    service_token: str = ""
    pass_token: str = ""
    region: str = DEFAULT_REGION
    watermark: int = DEFAULT_START_WATERMARK
    phone_id: str = ""

    def as_secrets(self) -> dict:
        return {
            "user_id": self.user_id,
            "c_user_id": self.c_user_id,
            "ssecurity": self.ssecurity,
            "service_token": self.service_token,
            "pass_token": self.pass_token,
            "region": self.region,
            "watermark": self.watermark,
            "phone_id": self.phone_id,
        }


class Login:
    """Zustandsbehafteter Login: start() -> ggf. 2FA -> code() -> Credentials."""

    def __init__(self, region: str = DEFAULT_REGION):
        self.http = Http()
        self.region = region
        self.username = ""
        self.sign = ""
        self.notification_url = ""
        self.context = ""
        self._ssecurity = ""
        self._c_user_id = ""
        self._user_id = ""
        self._pass_token = ""

    # -- Schritt 1+2 -------------------------------------------------------
    def _sign_and_post(self, captcha: str | None = None) -> dict:
        if not self.sign:
            r = self.http.request(
                "GET", f"{ACCOUNT}/pass/serviceLogin",
                params={"sid": "miothealth", "_json": "true"})
            self.sign = r.json().get("_sign", "")
            if not self.sign:
                raise CloudAuthError(
                    f"kein _sign von serviceLogin\n  HTTP {r.status}\n  Body: {r.text[:300]}")
        post = {
            "sid": "miothealth",
            "hash": hashlib.md5(self._password.encode()).hexdigest().upper(),
            "callback": STS_HEALTH,
            "qs": "?json=true&sid=miothealth&locale=de_DE",
            "user": self.username,
            "_json": "true",
        }
        if self.sign:
            post["_sign"] = self.sign
        if captcha:
            post["captCode"] = captcha
        r = self.http.request("POST", f"{ACCOUNT}/pass/serviceLoginAuth2", data=post)
        data = r.json()
        if not data:
            raise CloudAuthError(
                f"Login-Antwort nicht lesbar\n  HTTP {r.status}\n  Body: {r.text[:400]}")
        return data

    def start(self, username: str, password: str, captcha: str | None = None):
        """Login beginnen. Wirft CaptchaRequired oder TwoFactorRequired."""
        self.username = username
        self._password = password
        data = self._sign_and_post(captcha)
        code = data.get("code", -1)
        result = data.get("result", "")

        if code == 87001 and data.get("captchaUrl"):
            url = ACCOUNT + data["captchaUrl"]
            try:  # Bild laden, sonst setzt der Server captchaIck nicht
                self.http.request("GET", url)
            except CloudAuthError:
                pass
            raise CaptchaRequired(url, self.sign)

        if data.get("notificationUrl") and not data.get("location"):
            self._user_id = str(data.get("userId", ""))
            self._pass_token = data.get("passToken", "") or self.http.cookie("passToken")
            self._c_user_id = data.get("cUserId", "") or self.http.cookie("cUserId")
            self.notification_url = data["notificationUrl"]
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.notification_url).query)
            self.context = qs.get("context", [""])[0]
            self._ssecurity = data.get("ssecurity", "")
            raise TwoFactorRequired(self.notification_url, self.context)

        if result != "ok" or not data.get("location"):
            if code in (70016, 70017, 82001, 87001):
                raise CloudAuthError(
                    f"Login abgelehnt (Code {code}). Prüfe E-Mail/Passwort.\n"
                    f"  Body: {r_body(data)}")
            raise CloudAuthError(f"Login fehlgeschlagen: code={code} result={result}")

        self._ssecurity = data.get("ssecurity", "")
        self._user_id = str(data.get("userId", ""))
        self._c_user_id = data.get("cUserId", "")
        self._pass_token = data.get("passToken", "") or self.http.cookie("passToken")
        token = self._fetch_service_token(data["location"])
        return Credentials(
            user_id=self._user_id, c_user_id=self._c_user_id,
            ssecurity=self._ssecurity, service_token=token,
            pass_token=self._pass_token, region=self.region)

    def _fetch_service_token(self, location: str) -> str:
        self.http.headers["content-type"] = "application/x-www-form-urlencoded"
        r = self.http.request("GET", location)
        token = self.http.cookie("serviceToken")
        if not token:
            raise CloudAuthError(
                f"serviceToken fehlt nach STS\n  HTTP {r.status}  URL {r.url}\n"
                f"  Cookies: {[c.name for c in self.http.jar]}")
        return token

    # -- 2FA ---------------------------------------------------------------
    def send_email_code(self) -> None:
        """E-Mail-Ticket anfordern (Schritt 1-3 der 2FA-Kette)."""
        if not self.context:
            raise CloudAuthError("kein 2FA-Kontext - erst start() aufrufen")
        r = self.http.request("GET", self.notification_url)
        log.debug("authStart HTTP %s -> %s", r.status, r.url)
        self.http.request(
            "GET", f"{ACCOUNT}/identity/list",
            params={"sid": "miothealth", "context": self.context, "_locale": "de_DE"})
        dc = int(time.time() * 1000)
        r = self.http.request(
            "POST", f"{ACCOUNT}/identity/auth/sendEmailTicket",
            params={"_dc": str(dc), "sid": "miothealth", "context": self.context,
                    "mask": "0", "_locale": "de_DE"},
            data={"retry": "0", "icode": "", "_json": "true",
                  "ick": self.http.cookie("ick")},
            extra_headers={"X-Requested-With": "XMLHttpRequest"})
        body = r.json()
        if body.get("code") not in (0, None) and body.get("result") not in ("ok", None):
            raise CloudAuthError(
                f"E-Mail-Ticket abgelehnt: code={body.get('code')} "
                f"msg={body.get('message', '')}\n  HTTP {r.status}\n"
                f"  Body: {r.text[:300]}")

    def verify_email_code(self, otp: str) -> Credentials:
        """Code einloesen und die Kette bis zum serviceToken durchlaufen."""
        if not self.context:
            raise CloudAuthError("kein 2FA-Kontext - erst start() aufrufen")
        r = self.http.request(
            "POST", f"{ACCOUNT}/identity/auth/verifyEmail",
            params={"_flag": "8", "_json": "true", "sid": "miothealth",
                    "context": self.context, "mask": "0", "_locale": "de_DE"},
            data={"_flag": "8", "ticket": otp.strip(), "trust": "false",
                  "_json": "true", "ick": self.http.cookie("ick")},
            extra_headers={"X-Requested-With": "XMLHttpRequest"})
        j = r.json()
        log.info("2FA verifyEmail: HTTP %s code=%s result=%s location=%s",
                 r.status, j.get("code"), j.get("result"),
                 "ja" if j.get("location") else "nein")
        if not j:
            log.warning("2FA verifyEmail: Antwort nicht lesbar: %s", r.text[:300])
        finish = j.get("location")
        numeric_user_id = ""
        if finish:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(finish).query)
            numeric_user_id = qs.get("userId", [""])[0]

        if not finish:
            r0 = self.http.request(
                "GET", f"{ACCOUNT}/identity/result/check",
                params={"sid": "miothealth", "context": self.context, "_locale": "de_DE"},
                follow=False)
            finish = _location(r0)
        if not finish:
            raise CloudAuthError(
                f"E-Mail-Code nicht akzeptiert (code={j.get('code')}, "
                f"result={j.get('result')})\n  Body: {r.text[:300]}")

        end_url = finish
        if "identity/result/check" in finish:
            r1 = self.http.request("GET", finish, follow=False)
            end_url = _location(r1)
            log.info("2FA result/check: HTTP %s -> %s", r1.status,
                     (end_url or "<kein Location>")[:120])
        if not end_url:
            raise CloudAuthError(
                "Auth2/end-URL fehlt in der 2FA-Kette.\n"
                f"  finish: {finish[:200]}\n"
                "  Der Code war gueltig, aber Xiaomi hat keinen Redirect geliefert. "
                "Meist hilft: Anmeldung neu starten (Code erneut senden).")

        r2 = self.http.request("GET", end_url, follow=False)
        if r2.status == 200 and "Tips" in r2.text[:2000]:
            r2 = self.http.request("GET", end_url, follow=False)
        ext = (r2.headers or {}).get("extension-pragma") or ""
        ssecurity = ""
        if ext:
            try:
                ssecurity = json.loads(ext).get("ssecurity", "")
            except json.JSONDecodeError:
                log.warning("extension-pragma nicht lesbar: %s", ext[:120])

        log.info("2FA Auth2/end: HTTP %s extension-pragma=%s Location=%s",
                 r2.status, "ja" if ext else "nein",
                 "ja" if r2.headers.get("Location") else "nein")
        sts_url = _location(r2)
        if not sts_url and r2.text:
            idx = r2.text.find("https://sts")
            if idx != -1:
                end = r2.text.find('"', idx)
                sts_url = r2.text[idx:end if end != -1 else idx + 300]
        if not sts_url:
            raise CloudAuthError("STS-URL fehlt nach Auth2/end")
        service_token = self._fetch_service_token(sts_url)

        user_id = (numeric_user_id or self._user_id
                   or self.http.cookie("userId"))
        c_user_id = self._c_user_id or self.http.cookie("cUserId")
        pass_token = self.http.cookie("passToken") or self._pass_token

        # Kanonisch: ssecurity aus dem ersten Auth2-Response, sonst exchange.
        if not self._ssecurity and pass_token and user_id:
            fresh = Login(self.region)
            creds = exchange_pass_token(fresh.http, user_id, pass_token,
                                        sid="miothealth", region=self.region)
            self._ssecurity = creds.get("ssecurity", "")
            service_token = creds.get("service_token") or service_token
            c_user_id = creds.get("c_user_id") or c_user_id
        if not self._ssecurity:
            self._ssecurity = ssecurity
        if not self._ssecurity:
            raise CloudAuthError("kein ssecurity erhalten - Login unvollstaendig")

        return Credentials(user_id=user_id, c_user_id=c_user_id,
                           ssecurity=self._ssecurity, service_token=service_token,
                           pass_token=pass_token, region=self.region)


def r_body(data: dict) -> str:
    return json.dumps({k: v for k, v in data.items() if k != "ssecurity"},
                      ensure_ascii=False)[:300]


def exchange_pass_token(http: Http, user_id: str, pass_token: str, *,
                        sid: str = "miothealth",
                        region: str = DEFAULT_REGION) -> dict:
    """passToken -> ssecurity + serviceToken (stille Erneuerung, ohne 2FA)."""
    http.set_cookie("passToken", pass_token, "account.xiaomi.com")
    http.set_cookie("userId", user_id, "account.xiaomi.com")
    r = http.request("GET", f"{ACCOUNT}/pass/serviceLogin",
                     params={"_json": "true", "sid": sid, "_locale": "de_DE"})
    data = r.json()
    ssecurity = data.get("ssecurity", "")
    location = data.get("location", "")
    token = ""
    if location:
        try:
            r2 = http.request("GET", location)
            token = http.cookie("serviceToken")
            if not token:
                raise CloudAuthError(
                    f"serviceToken fehlt nach STS (HTTP {r2.status})")
        except CloudAuthError as e:
            log.warning("STS nach passToken: %s", e)
    return {
        "ssecurity": ssecurity,
        "service_token": token,
        "user_id": str(data.get("userId") or user_id),
        "c_user_id": data.get("cUserId", ""),
    }


# --------------------------------------------------------------------------
# Daten-API
# --------------------------------------------------------------------------

class MiFitnessApi:
    def __init__(self, creds: Credentials):
        self.creds = creds
        self.http = Http()
        self.base = f"https://{creds.region}.hlth.io.mi.com"
        domain = f"{creds.region}.hlth.io.mi.com"
        for name, value in (("userId", creds.user_id),
                            ("cUserId", creds.c_user_id),
                            ("serviceToken", creds.service_token),
                            ("locale", "de_de")):
            if value:
                self.http.set_cookie(name, value, domain)
        self.http.headers.update({
            "HandleParams": "true",
            "region_tag": creds.region,
            "Content-Type": "application/json",
        })

    def _get(self, path: str, data_obj: dict) -> dict:
        url = self.base + path
        params, snonce = build_get_params(url, data_obj, self.creds.ssecurity)
        r = self.http.request("GET", url, params=params)
        if r.status == 401:
            raise CloudAuthError(
                f"serviceToken abgelaufen (HTTP 401) bei {path}\n  Body: {r.text[:300]}")
        if r.status != 200:
            raise CloudApiError(f"HTTP {r.status} bei {path}\n  Body: {r.text[:300]}")
        try:
            plain = decrypt_rc4(snonce, r.text.strip())
            return json.loads(plain)
        except Exception as e:  # noqa: BLE001
            raise CloudApiError(
                f"Antwort nicht entschluesselbar: {e.__class__.__name__}: {e}\n"
                f"  Anfang: {r.text[:120]}") from e

    def health_page(self, watermark: int, limit: int = 50) -> dict:
        res = self._get("/app/v1/data/get_fitness_data_by_watermark",
                        {"userid": self.creds.user_id, "limit": limit,
                         "watermark": watermark})
        code = res.get("code", -1)
        if code != 0:
            raise CloudApiError(f"API-Code {code}: {json.dumps(res)[:300]}")
        return res.get("result", {})

    def fetch_since(self, watermark: int, max_pages: int = 8) -> tuple[list[dict], int]:
        items: list[dict] = []
        wm = watermark
        for _ in range(max_pages):
            page = self.health_page(wm)
            batch = page.get("data_list") or []
            items.extend(batch)
            wm = int(page.get("watermark", wm))
            if not page.get("has_more") or not batch:
                break
            time.sleep(0.3)
        return items, wm


# --------------------------------------------------------------------------
# Normalisierung: Cloud-Items -> Bridge-Samples
# --------------------------------------------------------------------------

def _parse_value(item: dict):
    raw = item.get("value", "")
    if not raw:
        return {}
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return raw


def _iso(ts) -> str:
    """Sekunden oder Millisekunden -> ISO-UTC. 0/None -> jetzt (kein Crash)."""
    try:
        v = float(ts)
    except (TypeError, ValueError):
        return datetime.now(timezone.utc).isoformat(timespec="seconds")
    if v <= 0:
        return datetime.now(timezone.utc).isoformat(timespec="seconds")
    if v > 1e11:          # Millisekunden
        v /= 1000.0
    try:
        return datetime.fromtimestamp(v, tz=timezone.utc).isoformat(timespec="seconds")
    except (ValueError, OSError, OverflowError):
        return datetime.now(timezone.utc).isoformat(timespec="seconds")


def normalize_items(items: list[dict]) -> list[dict]:
    """Cloud-data_list -> [{metric, value, ts}]. Dedupliziert per Zeitstempel."""
    out: dict[tuple[str, str], dict] = {}
    steps_by_ts: dict[str, dict] = {}

    for item in items:
        raw_key = item.get("key", "")
        key = KEY_ALIASES.get(raw_key, "")
        ts = item.get("time") or item.get("update_time") or 0
        if not ts:
            ts = 0  # explizit: kein Zeitstempel -> _iso liefert "jetzt"
        val = _parse_value(item)
        if not isinstance(val, dict):
            continue
        ts_iso = _iso(ts)

        def put(metric: str, value, when: str = ts_iso):
            if value in (None, ""):
                return
            out[(metric, when)] = {"metric": metric, "value": value, "ts": when}

        if key == KEY_STEPS:
            # Server schickt denselben Intervall-Block erneut -> ersetzen, nicht addieren
            steps_by_ts[str(ts)] = {
                "steps": val.get("steps", 0),
                "distance": val.get("distance", 0),
                "calories": val.get("calories", 0),
                "ts": ts_iso,
            }
        elif key == KEY_HEART_RATE:
            put("heart_rate", val.get("bpm"))
        elif key == KEY_RESTING_HEART_RATE:
            put("resting_heart_rate", val.get("bpm"))
        elif key == KEY_SLEEP:
            if val.get("bedtime"):
                when = _iso(val["bedtime"])
                put("sleep_total", val.get("duration"), when)
                put("sleep_deep", val.get("sleep_deep_duration"), when)
                put("sleep_light", val.get("sleep_light_duration"), when)
                put("sleep_rem", val.get("sleep_rem_duration", val.get("rem_duration")), when)
                awake_dur = val.get("awake_duration") or val.get("sleep_awake_duration")
                put("sleep_awake", awake_dur, when)   # Anzahl (awake_count) ist keine Dauer
                put("sleep_efficiency", val.get("sleep_efficiency"), when)
                put("sleep_avg_hr", val.get("avg_hr"), when)
        elif key == KEY_WEIGHT:
            put("weight", val.get("weight"))
        elif key == KEY_SPO2:
            put("spo2", val.get("spo2") or val.get("value") or val.get("blood_oxygen"))
        elif key == KEY_VITALITY:
            put("vitality_high", val.get("daily_high_intensity_vitality"))
            put("vitality_medium", val.get("daily_medium_intensity_vitality"))
            put("vitality_low", val.get("daily_low_intensity_vitality"))
        elif key == KEY_VALID_STAND:
            put("stand_hours", val.get("valid_stand") or val.get("stand"))

    # Schritte: pro Tag summieren, Wert auf 23:59 des Tages
    by_day: dict[str, dict[str, float]] = {}
    for ts_str, bucket in steps_by_ts.items():
        day = bucket["ts"][:10]
        agg = by_day.setdefault(day, {"steps": 0.0, "distance": 0.0, "calories": 0.0})
        for m in ("steps", "distance", "calories"):
            try:
                agg[m] += float(bucket[m] or 0)
            except (TypeError, ValueError):
                pass
    for day, agg in by_day.items():
        for metric in ("steps", "distance", "calories"):
            if agg[metric]:
                # Mittag UTC statt 23:59 UTC: der lokale Kalendertag bleibt
                # in +-12 h Zeitzonen derselbe (war sonst ein Tag zu spaet).
                out[(metric, f"{day}T12:00:00+00:00")] = {
                    "metric": metric,
                    "value": round(agg[metric], 2),
                    "ts": f"{day}T12:00:00+00:00",
                }
    return list(out.values())
