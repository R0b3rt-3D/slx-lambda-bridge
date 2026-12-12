# Loxone (HTTP)

> **Status: gegen einen echten Kessel getestet.**

Die Bridge stellt die Werte auf Port 8080 als einfachen Text bereit, den Loxone über einen
**Virtuellen HTTP-Eingang** einlesen kann.

## Endpunkte

| Pfad | Inhalt |
|---|---|
| `/loxone` | je Zeile `name=wert` (nur Zahlen/Booleans), plus `online=0/1` |
| `/json` | alles inkl. Status als JSON (zur Diagnose) |

Beispielausgabe von `/loxone`:

```
online=1
kessel_temp=72.5
abgas_temp=140.3
rest_o2=8.1
pumpe=1
fuelltuer_zu=1
```

## Einrichtung in Loxone Config

1. **Virtueller HTTP-Eingang** anlegen, Adresse `http://<host>:8080/loxone`, zyklisch abfragen
   (z. B. alle 30 s).
2. Je Wert einen **Virtuellen HTTP-Eingang-Befehl** anlegen. Befehlserkennung als
   `<name>=\v`, z. B. für die Kesseltemperatur:

   ```
   Befehlserkennung:  kessel_temp=\v
   ```

   `\v` übernimmt die Zahl hinter dem `=` bis zum Zeilenende.
3. Für Booleans (z. B. `pumpe=\v`, `fuelltuer_zu=\v`) liefert die Bridge `0`/`1`.

Die verfügbaren Namen entsprechen den Schlüsseln in [datenpunkte.md](datenpunkte.md).
