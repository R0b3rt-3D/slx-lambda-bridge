# Datenpunkte

Zuordnung Variable → Bedeutung → Umrechnung. Bestätigt gegen die Display-Anzeige des Geräts.

> Gilt für die Steuerungs-Software **Salamander 09.04.080** (Anlage **SLX**). Andere Versionen können
> andere Belegungen haben. Die Live-Webseite zeigt alle Variablen mit Filter – damit lässt sich die
> Zuordnung am eigenen Gerät nachprüfen.

## Temperaturen

| Wert | Variable | Umrechnung |
|---|---|---|
| Kessel | `HZS52101.Temp1` | ÷10 °C, −3000 = kein Fühler |
| Abgas | `HZS52101.Temp2` | ÷10 °C |
| Puffer oben | `HZS52101.Temp3` | ÷10 °C |
| Puffer Mitte | `HZS52101.Temp4` | ÷10 °C |
| Rücklauf | `HZS52101.Temp5` | ÷10 °C |
| Kessel-Soll | `BoilerManager1.BoilerTempSetValue` | ÷10 °C |
| Abgas-Soll | `WoodBrickBurner1.ExhaustTempSetValueVisu` | ÷10 °C |

## Verbrennung / Luft

| Wert | Variable | Umrechnung |
|---|---|---|
| Rest-O₂ | `LambdaController1.sRestO2` | ÷1000 % |
| O₂-Soll | `WoodBrickBurner1.O2SetValueVisu` | ÷1000 % |
| Saugzug | `ExhaustFanController1.FanSpeedPercent` | ÷10 % |
| Primärluft | `PriAirManager.FanSpeedPercent` | ÷10 % |
| Sekundärluft | `SecAirManager.FanSpeedPercent` | ÷10 % |

## Zustände

| Wert | Variable | Bedeutung |
|---|---|---|
| Holz-Zustand | `WoodBrickBurner1.WoodBoilerMode` | 0 Aus, 1 Heizen, 2 Zünden, 3 Vorheizen, 4 Regeln, 5 Ausbrennen, 6 Glut, 7 Fehler, 8 Befüllen |
| Kessel-Zustand | `BoilerManager1.ActBoilerState` | 0 Bereit, 1 Warten, 2 Anheizen, 3 Regeln, 4 Stopp, 5 Fehler |

## Digitale Ein-/Ausgänge

| Wert | Variable | Bedeutung |
|---|---|---|
| Fülltür | `HZS52101.DI1` | 1 = zu |
| Kesselpumpe | `HZS52101.DO7` | 1 = an |
| STB | `HZS52101.DI_STB` | 1 = ok |
| Sicherung Motor | `HZS52101.Motor_Fuse` | 1 = ok |
| Sicherung Magnet | `HZS52101.Magnetic_Fuse` | 1 = ok |
| Netzteil 24 V | `HZS52101.DI9_DCOK` | 1 = ok |

## Tauscher-Reinigung

| Wert | Variable | Bedeutung |
|---|---|---|
| Modus | `ExchangerCleaning1.WorkingMode` | 7 = läuft |
| Restzeit | `ExchangerCleaning1.TimeRemaining` | gepackt: Byte 3 = h, Byte 2 = min, Byte 1 = s |

## Hinweis zur Schreibweise

Variablennamen sind **nicht** von Groß-/Kleinschreibung abhängig: Die Auflösung über `_VARLIST`
vergleicht in Großbuchstaben. `HZS52101.Temp1` und `HZS52101.TEMP1` bezeichnen dieselbe Variable.
