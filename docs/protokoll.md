# Protokoll (LASAL-Online, TCP 1954)

Kurzbeschreibung des verwendeten Teils des Protokolls. Es werden **ausschließlich lesende** Befehle
genutzt; der Client (`lslonline.py`) kann technisch keine anderen senden.

## Rahmen

Request und Reply sind gleich aufgebaut: 12-Byte-Header (little endian), dann ein Block, dann Nutzdaten.

| Feld | Typ | Bedeutung |
|---|---|---|
| magic | u16 | `0x0001` |
| seq | u16 | Sequenznummer; der Reply spiegelt sie |
| blklen | u16 | Request: Länge des Befehlsblocks (= 1); Reply: Länge des Statusblocks (= 3) |
| datalen | u32 | Länge der folgenden Nutzdaten |
| chk | u16 | Prüfsumme: Summe aller sechs u16 ergibt `0xFFFF` |

Reply-Statusblock: `[0]` Befehlsstatus (0 = ok), `[1]` Applikationsstatus, `[2]` Flags.

## Verwendete Befehle (nur diese vier)

| Code | Name | Zweck |
|---|---|---|
| `0x01` | LOGIN | Anmeldung mit festem Textstring |
| `0x6D` | GETPROTOCOLVERSION | Protokollversion abfragen |
| `0x65` | GETVARADR | Variablenname → Adresse |
| `0x42` | GETDATA | Speicher lesen (max. 4096 Byte) |

Alle übrigen Befehle (Schreiben, Reset, Run, Laden …) sind im Client nicht implementiert und werden
durch eine Whitelist abgewiesen.

## Namensauflösung über `_VARLIST`

`GETVARADR` kennt nur globale Symbole, keine Objekt-Member. Die Visualisierung hält aber ein
Verzeichnis aller angezeigten Variablen (`_VARLIST`) im Speicher: eine Anzahl, ein Namenspool und je
Variable einen Datensatz mit Typ und der Adresse eines 12-Byte-Slots. Der eigentliche Wert steht als
`int32` bei Slot-Offset +4.

Weil diese Adressen im Heap liegen, können sie sich bei jedem Neustart der Steuerung ändern – der
Client löst sie deshalb bei **jeder** Verbindung neu auf.

## Reproduzierbarkeit ohne Gerät

`python lslonline.py selftest` startet einen Mock-Server, der dieses Verhalten nachbildet, und prüft
Rahmen/Prüfsumme, Whitelist, Login, Version, `GETVARADR`, `GETDATA` und einen Fehlerfall.
