# Home Assistant (MQTT)

> **Status: noch ungetestet.** Die MQTT-Anbindung inkl. Auto-Discovery ist implementiert, war aber
> mangels Broker noch nicht im Live-Betrieb. Rückmeldungen willkommen.

## Voraussetzung

Ein MQTT-Broker (z. B. das Home-Assistant-Add-on „Mosquitto") und die MQTT-Integration in Home
Assistant mit aktiviertem Discovery (Standardpräfix `homeassistant`).

## Einrichtung

In der `.env` die Broker-Daten setzen, dann die Bridge starten:

```ini
MQTT_HOST=192.0.2.20
MQTT_PORT=1883
MQTT_USER=kessel
MQTT_PASS=geheim
```

```bash
docker compose --profile bridge up -d
```

Die Bridge veröffentlicht beim Verbinden automatisch Discovery-Konfigurationen. In Home Assistant
erscheint daraufhin ein Gerät **„Holzkessel Attack SLX"** mit Sensoren für Temperaturen, Rest-O₂,
Luftklappen, Betriebszustände sowie Binärsensoren (Pumpe, Fülltür, STB, Sicherungen, Netzteil,
Tauscherreinigung, Ausbrennen/Nachlegen).

## Topics

| Topic | Inhalt |
|---|---|
| `attack_kessel/state` | alle Werte als JSON |
| `attack_kessel/status` | `online` / `offline` |
| `homeassistant/.../attack_kessel/.../config` | Discovery (retained) |

Das Topic-Präfix lässt sich über `MQTT_TOPIC` ändern, das Discovery-Präfix über `HA_DISCOVERY_PREFIX`.
