# slx-lambda-bridge

Liest einen Holzvergaserkessel der **SLX-Lambda-Serie** (Sigmatek-Bedienteil, Steuerungs-Software
„Salamander" 09.04) über das Netzwerk aus und stellt die Werte für Smarthome-Systeme bereit:

- **Recorder + Live-Webseite** (Port 8090): liest zyklisch alle Variablen der Steuerung, speichert
  Änderungen als Tagesdateien (JSONL) und zeigt Kacheln, Verlaufsdiagramme und eine filterbare Liste
  aller Variablen im Browser.
- **Bridge** (Port 8080): liefert ausgewählte, umgerechnete Werte an **Home Assistant** (MQTT mit
  Auto-Discovery) und an **Loxone** (HTTP, Zeilen `name=wert`).

## 🔒 Sicherheitszusage: ausschließlich lesend

Dieses Werkzeug kann die Steuerung **nicht verändern**. Der Protokoll-Client (`lslonline.py`) besitzt
eine harte Befehls-Whitelist und kennt nur vier Befehle: Login, Protokollversion abfragen,
Variablenadresse auflösen und Speicher lesen. Schreibende oder steuernde Befehle sind **nicht
implementiert** – jeder andere Befehl wird im Code mit einem Fehler abgewiesen. Es werden keine
Sollwerte, keine Schaltzustände und keine Parameter gesetzt.

## Status

- Recorder und Webseite laufen produktiv (Synology-NAS).
- HTTP-Ausgabe für Loxone ist gegen einen echten Kessel getestet.
- MQTT/Home-Assistant-Discovery ist implementiert, aber **noch ungetestet** (es stand noch kein Broker bereit).

## Schnellstart (Docker)

Voraussetzung: Docker mit Compose, Netzwerkzugriff auf den Kessel (TCP 1954).

```bash
git clone https://github.com/R0b3rt-3D/slx-lambda-bridge.git
cd slx-lambda-bridge
cp .env.example .env         # danach KESSEL_HOST auf die IP des Kessels setzen
docker compose up -d --build
```

Danach: Live-Webseite unter `http://<host>:8090/`.

Bridge (MQTT/HA + HTTP für Loxone) zusätzlich starten:

```bash
docker compose --profile bridge up -d
```

## Ohne Docker

```bash
pip install "paho-mqtt>=2,<3"
export KESSEL_HOST=192.0.2.10         # IP des Kessels (Windows: set KESSEL_HOST=...)
python kessel_recorder.py            # Recorder + Webseite auf :8090
# oder:
python kessel_bridge.py              # MQTT + HTTP auf :8080
```

Ganz ohne Gerät lässt sich der Protokoll-Client testen:

```bash
python lslonline.py selftest         # startet einen Mock-Server und prüft den Client
```

## Konfiguration (Umgebungsvariablen)

| Variable | Pflicht | Default | Bedeutung |
|---|---|---|---|
| `KESSEL_HOST` | ja | – | IP oder Hostname des Kessels |
| `KESSEL_PORT` | nein | `1954` | LASAL-Online-Port |
| `INTERVAL_SEC` | nein | `30` | Abfrageintervall Recorder (Sekunden) |
| `WEB_PORT` | nein | `8090` | Port der Live-Webseite (0 = aus) |
| `OUT_DIR` | nein | `/data` | Zielordner der Aufzeichnungen |
| `POLL_SEC` | nein | `30` | Abfrageintervall Bridge |
| `HTTP_PORT` | nein | `8080` | Port der Bridge (Loxone/JSON) |
| `MQTT_HOST` | nein | leer | MQTT-Broker; leer = MQTT aus, nur HTTP |
| `MQTT_PORT` / `MQTT_USER` / `MQTT_PASS` | nein | `1883` / leer / leer | MQTT-Zugang |

## Werte (Auszug)

| Wert | Variable | Umrechnung |
|---|---|---|
| Kessel / Abgas / Puffer / Rücklauf | `HZS52101.Temp1…5` | ÷10 °C |
| Kessel-Soll | `BoilerManager1.BoilerTempSetValue` | ÷10 °C |
| Rest-O₂ | `LambdaController1.sRestO2` | ÷1000 % |
| Holz-Abbrandzustand | `WoodBrickBurner1.WoodBoilerMode` | Enum (0 Aus … 5 Ausbrennen …) |
| Kesselpumpe / Fülltür | `HZS52101.DO7` / `HZS52101.DI1` | 1 = an / 1 = zu |

Die vollständige Liste mit Bedeutung und Umrechnung steht in [docs/datenpunkte.md](docs/datenpunkte.md).
Weitere Doku: [docs/protokoll.md](docs/protokoll.md), [docs/homeassistant.md](docs/homeassistant.md),
[docs/loxone.md](docs/loxone.md).

> **Hinweis:** Die Zuordnung der Variablen gilt für die Steuerungs-Software Salamander 09.04.080 (Anlage SLX).
> Andere Versionen können abweichende Belegungen haben – die Variablenliste der Webseite hilft beim Nachprüfen.

## Rechtlicher Hinweis

Dies ist ein **inoffizielles** Interoperabilitätsprojekt. Es besteht **keine Verbindung** zu den
Herstellern des Kessels oder der Steuerung; genannte Produkt- und Firmennamen sind Marken ihrer
jeweiligen Inhaber und werden nur zur Beschreibung der Kompatibilität verwendet. Das Protokoll wurde
zum Zweck der Interoperabilität analysiert. Der Zugriff erfolgt **ausschließlich lesend**. Die Nutzung
geschieht **auf eigene Gefahr** – ohne jede Gewähr (siehe [LICENSE](LICENSE)).

## Lizenz

MIT – siehe [LICENSE](LICENSE).
