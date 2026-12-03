"""MQTT-Publisher: Tagessummen und Messwerte an einen Broker senden.

Reines stdlib-Implementierung von MQTT 3.1.1 (CONNECT/PUBLISH/DISCONNECT),
gerade genug fuer Home Assistant. Kein Paket noetig.

    mibandbridge mqtt --host broker --port 1883 [--user U --password P]
                      [--prefix miband] [--discovery]
"""

from __future__ import annotations

import json
import logging
import socket
import struct
from datetime import datetime, timezone

from .store import Store

log = logging.getLogger("mibandbridge.mqtt")

# Metrik -> (HA-Unit, device_class, state_class)
HA_META = {
    "steps": ("steps", None, "total_increasing"),
    "distance": ("m", "distance", "total_increasing"),
    "calories": ("kcal", "energy", "total_increasing"),
    "floors": ("", None, "total_increasing"),
    "heart_rate": ("bpm", None, "measurement"),
    "resting_heart_rate": ("bpm", None, "measurement"),
    "spo2": ("%", None, "measurement"),
    "stress": ("", None, "measurement"),
    "sleep_total": ("min", "duration", "total_increasing"),
    "sleep_deep": ("min", "duration", "total_increasing"),
    "sleep_light": ("min", "duration", "total_increasing"),
    "sleep_rem": ("min", "duration", "total_increasing"),
    "sleep_awake": ("min", "duration", "total_increasing"),
    "battery": ("%", "battery", "measurement"),
    "weight": ("kg", "weight", "measurement"),
    "body_fat": ("%", None, "measurement"),
    "vo2max": ("ml/kg/min", None, "measurement"),
}

_QOS0 = 0


def _encode_len(n: int) -> bytes:
    out = b""
    while True:
        b = n % 128
        n //= 128
        if n:
            out += bytes([b | 0x80])
        else:
            return out + bytes([b])


def _str(s: str) -> bytes:
    b = s.encode()
    return struct.pack("!H", len(b)) + b


class Mqtt:
    """Minimaler MQTT-3.1.1-Client (nur QoS 0)."""

    def __init__(self, host: str, port: int = 1883, *, client_id: str = "mibandbridge",
                 user: str | None = None, password: str | None = None,
                 keepalive: int = 60, timeout: float = 10.0):
        self.host, self.port = host, port
        self.client_id, self.user, self.password = client_id, user, password
        self.keepalive, self.timeout = keepalive, timeout
        self.sock: socket.socket | None = None

    def connect(self) -> None:
        self.sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        flags = 0x02  # clean session
        payload = _str(self.client_id)
        if self.user is not None:
            flags |= 0x80
            payload += _str(self.user)
            if self.password is not None:
                flags |= 0x40
                payload += _str(self.password)
        var = _str("MQTT") + bytes([4, flags]) + struct.pack("!H", self.keepalive)
        pkt = bytes([0x10]) + _encode_len(len(var) + len(payload)) + var + payload
        self.sock.sendall(pkt)
        # CONNACK
        hdr = self._read(4)
        if hdr[0] >> 4 != 2 or hdr[3] != 0:
            raise ConnectionError(f"MQTT CONNACK fehlgeschlagen: {hdr!r}")

    def _read(self, n: int) -> bytes:
        assert self.sock
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("Broker hat Verbindung geschlossen")
            buf += chunk
        return buf

    def publish(self, topic: str, payload: str, *, retain: bool = True) -> None:
        assert self.sock
        body = _str(topic) + payload.encode()
        pkt = bytes([0x30 | (_QOS0 << 1) | (1 if retain else 0)]) + _encode_len(len(body)) + body
        self.sock.sendall(pkt)

    def close(self) -> None:
        if self.sock:
            try:
                self.sock.sendall(bytes([0xE0, 0x00]))
            except OSError:
                pass
            self.sock.close()
            self.sock = None

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, *a):
        self.close()


def _payload(store: Store) -> dict[str, object]:
    summary = store.summary()
    values = {k: v for k, v in summary.items() if not k.endswith("__ts")}
    device = "mi-band"
    devs = store.devices()
    if devs:
        device = devs[0]["device"]
    return {"device": device, "values": values}


def publish_once(store: Store, mqtt: Mqtt, *, prefix: str = "miband",
                 discovery: bool = False) -> int:
    data = _payload(store)
    device = data["device"]
    values: dict = data["values"]  # type: ignore[assignment]
    n = 0
    for metric, value in values.items():
        if value is None:
            continue
        mqtt.publish(f"{prefix}/{metric}/state", str(value))
        n += 1
        if discovery:
            unit, dev_class, state_class = HA_META.get(metric, (None, None, None))
            cfg = {
                "name": f"MiBand {metric}",
                "state_topic": f"{prefix}/{metric}/state",
                "unique_id": f"miband_{device}_{metric}",
                "unit_of_measurement": unit,
                "device_class": dev_class,
                "state_class": state_class,
                "device": {"identifiers": [f"miband_{device}"], "name": "Mi Band",
                           "model": "Xiaomi Smart Band", "manufacturer": "Xiaomi"},
            }
            cfg = {k: v for k, v in cfg.items() if v not in (None, "")}
            mqtt.publish(f"homeassistant/sensor/miband_{metric}/config",
                         json.dumps(cfg), retain=True)
            n += 1
    store.set_config("last_mqtt_publish", datetime.now(timezone.utc).isoformat(timespec="seconds"))
    store.log("mqtt", f"{n} Topics gesendet")
    log.info("MQTT: %s Topics", n)
    return n


def mqtt_loop(store: Store, host: str, port: int, *, user: str | None = None,
              password: str | None = None, prefix: str = "miband",
              interval: float = 300.0, discovery: bool = True,
              client_id: str = "mibandbridge") -> None:
    """Dauer-Publisher: verbindet neu bei Bedarf."""
    import time

    while True:
        try:
            # keepalive muss > publish-Intervall sein, sonst trennt der Broker
            with Mqtt(host, port, client_id=client_id, user=user, password=password,
                      keepalive=max(60, int(interval) + 30)) as m:
                publish_once(store, m, prefix=prefix, discovery=discovery)
                while True:
                    time.sleep(interval)
                    publish_once(store, m, prefix=prefix, discovery=False)
        except (OSError, ConnectionError) as e:
            log.warning("MQTT-Verbindung fehlgeschlagen: %s", e)
            store.log("mqtt", f"Verbindung fehlgeschlagen: {e}")
            time.sleep(15)