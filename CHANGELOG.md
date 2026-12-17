# Changelog

Nennenswerte Änderungen an diesem Projekt. Datumsbasiert (noch keine Versionsnummern).

## 2026-12-17

### Neu
- **Abbrand-Auswertung** (`kessel_abbrand.py`, Endpoint `/api/abbraende`): erkennt einzelne
  Abbrände aus den Aufzeichnungen und berechnet je Abbrand Dauer, geladene Energie,
  geschätzte Holzmenge, Phasen, Spitzenwerte, Tauscher-Reinigungen sowie:
  - **O₂-Qualität**: mittlere Abweichung vom O₂-Soll und Anteil der Brennzeit mit O₂ > 10 %.
  - **Puffer-Durchladung**: wie weit der untere Pufferfühler den nutzbaren Hub (28→75 °C) erreichte.
  - **Nachlegen-Zähler (entprellt)**: kurze Tür-Öffnungen (Nachsehen) und das Anheizen zählen nicht.
- **Holz-Einwurf wiegen + echter Wirkungsgrad**: auf der Webseite kann gewogenes Holz
  (Menge, Holzart, Wassergehalt) eingetragen werden (`GET/POST /api/holz`). Daraus wird je Abbrand
  η = geladene Pufferenergie ÷ Brennstoffenergie berechnet. Heizwert je Holzart (atro) mit
  Feuchtekorrektur: Hu = atro·(1−w) − 0,68·w. Nur Nutzereingabe in einer NAS-Datei – nie zum Kessel.
- **Frei wählbarer Verlaufszeitraum** auf der Webseite: Presets (1 h … 30 Tage, alles) plus
  benutzerdefinierter Zeitraum; längere Zeiträume werden aus den JSONL-Tagesdateien gelesen.
- **Nachlegen-Erkennung per Umgebungsvariablen** konfigurierbar:
  `NACHLEGE_MIN_S` (Default 60), `NACHLEGE_AB_BRENNDAUER_S` (Default 21600 = 6 h),
  `NACHLEGE_MIN_ABSTAND_S` (Default 3600).

### Geändert
- Fühler `HZS52101.Temp4` umbenannt von „Puffer Mitte" auf **„Puffer unten"**: der Kessel hat nur
  einen oberen und einen unteren Pufferfühler, der untere sitzt unten am letzten Puffer.
  (Hinweis: `docs/datenpunkte.md` nennt ihn noch „Puffer Mitte".)
- Bridge liefert zusätzlich berechnete Kennzahlen: **Leistung %**, **Puffer-Ladung %**,
  **gespeicherte Energie (kWh)**.
- `Dockerfile` nimmt `kessel_abbrand.py` ins Image auf.

## 2026-12-12

- **Erste Veröffentlichung**: Recorder + Live-Webseite (Port 8090), Bridge für Home Assistant
  (MQTT mit Auto-Discovery) und Loxone (HTTP, Port 8080), read-only LASAL-Online-Client mit
  Befehls-Whitelist, Dokumentation (Protokoll, Datenpunkte, HA, Loxone) und geräteloser Selftest.
