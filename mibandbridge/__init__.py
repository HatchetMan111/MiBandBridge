"""MiBandBridge - lokale Ablage und Home-Assistant-Anbindung fuer Mi-Band-Daten.

Reines Python 3.10+, nur Standardbibliothek. Keine Cloud, keine externen Pakete.

Die Daten kommen aus einer der drei Quellen (siehe docs/QUELLEN.md):
  1. Mi Fitness Cloud  -> CLI: mibandbridge sync
  2. Home Assistant    -> HA REST-API (Token)
  3. MQTT              -> beliebiger Publisher, z. B. Gadgetbridge/ESPResSo
"""

__version__ = "0.1.0"