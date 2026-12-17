#!/usr/bin/env python3
"""
kessel_abbrand.py - Abbrand-Auswertung aus den Recorder-JSONL-Dateien (strikt read-only Analyse).

Segmentiert aus kessel_YYYY-MM-TT.jsonl einzelne Abbraende (WoodBoilerMode != Aus) und berechnet je Abbrand:
  Start/Ende/Dauer, Phasen-Zeitpunkte, Spitzen (Abgas/Kessel/Puffer), erzeugte Energie, geschaetzte Holzmenge,
  Anzahl Nachlegen (Fuelltuer) und Tauscher-Reinigungen.

Erzeugte Energie = Ladomat-Durchfluss * c_wasser * Integral(Kessel - Ruecklauf) dt ueber die Pumpenlaufzeit.
Das ist unabhaengig davon, ob das Haus entnimmt (anders als der reine Puffer-Temperaturhub).

Vorgaben Nutzer 2026-12-13: Ladomat/Wilo Stufe 1 ~560 L/h, Wirkungsgrad ~85 %, Nadelholz ~4,1 kWh/kg (~20 %).
Konstanten unten anpassbar (Durchfluss verfeinerbar, sobald ein Loxone-5-Fuehler-Stand am Lade-Hoehepunkt vorliegt).

Aufruf:  python kessel_abbrand.py <datei1.jsonl> [datei2.jsonl ...]
         python kessel_abbrand.py --dir /data            (alle kessel_*.jsonl im Ordner)
"""
import os, json, sys, glob, argparse
from datetime import datetime

# ---- Konfiguration ----
LADOMAT_FLOW = 560.0      # L/h  (Wilo Stufe 1 am Laddomat; aus Energiebilanz ermittelt)
C_WASSER = 1.163          # Wh/(L*K)
WIRKUNGSGRAD = 0.85       # Kessel-Wirkungsgrad fuer die Holzmengen-Schaetzung
HEIZWERT = 4.1            # kWh/kg lufttrockenes Nadelholz (~20 % Feuchte)

# ---- relevante Variablen (Rohwerte; Temperaturen /10) ----
V_MODE = 'WOODBRICKBURNER1.WOODBOILERMODE'
V_KESSEL, V_ABGAS = 'HZS52101.TEMP1', 'HZS52101.TEMP2'
V_POBEN, V_PUNTEN, V_RUECK = 'HZS52101.TEMP3', 'HZS52101.TEMP4', 'HZS52101.TEMP5'
V_PUMPE, V_TUER, V_CLEAN = 'HZS52101.DO7', 'HZS52101.DI1', 'EXCHANGERCLEANING1.WORKINGMODE'
V_O2I, V_O2S = 'LAMBDACONTROLLER1.SRESTO2', 'WOODBRICKBURNER1.O2SETVALUEVISU'
RELEVANT = [V_MODE, V_KESSEL, V_ABGAS, V_POBEN, V_PUNTEN, V_RUECK, V_PUMPE, V_TUER, V_CLEAN, V_O2I, V_O2S]

# Nachlegen-Erkennung (entprellt) - alle Schwellen per Umgebungsvariable ueberschreibbar:
#   NACHLEGE_MIN_S            Tuer-Offen-Dauer, ab der eine Oeffnung ueberhaupt als Nachlegen gelten kann (s)
#   NACHLEGE_AB_BRENNDAUER_S  erst ab dieser Brenndauer seit Abbrandstart zaehlt ein Nachlegen -
#                             davor ist alles Anheizen/Startphase (Default 6 h)
#   NACHLEGE_MIN_ABSTAND_S    Mindestabstand zwischen zwei gezaehlten Nachlegen (s)
def _envf(name, default):
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return float(default)

MIN_NACHLEGE_S = _envf('NACHLEGE_MIN_S', 60)
MIN_BRENNDAUER_S = _envf('NACHLEGE_AB_BRENNDAUER_S', 6 * 3600)
MIN_ABSTAND_S = _envf('NACHLEGE_MIN_ABSTAND_S', 3600)
# Puffer-Durchladung: unterer Fuehler (ganz unten an Puffer 2) relativ zum nutzbaren Hub.
T_REF, T_VOLL = 28.0, 75.0

MODE_NAME = {0: 'Aus', 1: 'Heizen', 2: 'Zuenden', 3: 'Vorheizen', 4: 'Regeln',
             5: 'Ausbrennen', 6: 'Glut', 7: 'Fehler', 8: 'Befuellen'}


def _ts(s):
    return datetime.strptime(s, '%Y-%m-%dT%H:%M:%S').timestamp()


def _iso(ts):
    return datetime.fromtimestamp(ts).strftime('%Y-%m-%d %H:%M:%S')


def stichproben(pfade):
    """Replay der JSONL (voll + delta) -> sortierte Liste (ts, {var: rohwert}) der relevanten Variablen."""
    cur, out = {}, []
    for p in sorted(pfade):
        try:
            f = open(p, encoding='utf-8')
        except OSError:
            continue
        with f:
            for zeile in f:
                try:
                    o = json.loads(zeile)
                except ValueError:
                    continue
                if o.get('art') not in ('voll', 'delta'):
                    continue
                w = o.get('werte', {})
                for k in RELEVANT:
                    if k in w:
                        cur[k] = w[k]
                if V_MODE in cur:
                    out.append((_ts(o['t']), dict(cur)))
    return out


def _t(s, name, div=10.0):
    v = s.get(name)
    return None if v is None or v <= -3000 else v / div


def auswerten(pfade):
    """Liste von Abbrand-Berichten (aeltester zuerst)."""
    sp = stichproben(pfade)
    burns, cur, prev = [], None, None
    for ts, s in sp:
        mode = s.get(V_MODE)
        aktiv = mode not in (None, 0)
        if aktiv and cur is None:
            cur = {'start': ts, 'phasen': {}, 'integral_Kh': 0.0, 'pumpe_h': 0.0,
                   'abgas_max': 0.0, 'kessel_max': 0.0, 'poben_max': 0.0, 'punten_max': 0.0,
                   'nachlegen': 0, 'tueroeffnungen': 0, 'reinigungen': 0,
                   'o2_zeit_h': 0.0, 'o2_abw_Kh': 0.0, 'o2_hoch_h': 0.0,
                   '_tuer': None, '_tuer_auf': None, '_letztes_nachlegen': None, '_clean': None}
        if cur is not None:
            _update(cur, ts, s, prev)
        if (not aktiv) and cur is not None:
            cur['ende'] = ts
            _finalisieren(cur)
            burns.append(cur)
            cur = None
        prev = (ts, s)
    if cur is not None:
        cur['ende'] = sp[-1][0]
        cur['laufend'] = True
        _finalisieren(cur)
        burns.append(cur)
    return burns


def _update(cur, ts, s, prev):
    mode = s.get(V_MODE)
    if isinstance(mode, int) and mode not in cur['phasen']:
        cur['phasen'][mode] = ts
    for key, vn in (('abgas_max', V_ABGAS), ('kessel_max', V_KESSEL),
                    ('poben_max', V_POBEN), ('punten_max', V_PUNTEN)):
        v = _t(s, vn)
        if v is not None and v > cur[key]:
            cur[key] = v
    # Nachlegen (entprellt): Tuer 1->0 = aufgemacht; beim Zumachen (0->1) die Offen-Dauer bewerten.
    tuer = s.get(V_TUER)
    if cur['_tuer'] == 1 and tuer == 0:                                     # aufgemacht
        cur['_tuer_auf'] = ts
    elif cur['_tuer'] == 0 and tuer == 1 and cur['_tuer_auf'] is not None:  # zugemacht
        dauer = ts - cur['_tuer_auf']
        cur['tueroeffnungen'] += 1
        seit_start = cur['_tuer_auf'] - cur['start']
        seit_letztem = (cur['_tuer_auf'] - cur['_letztes_nachlegen']) if cur['_letztes_nachlegen'] else float('inf')
        if dauer >= MIN_NACHLEGE_S and seit_start >= MIN_BRENNDAUER_S and seit_letztem >= MIN_ABSTAND_S:
            cur['nachlegen'] += 1                                           # echtes Nachlegen
            cur['_letztes_nachlegen'] = cur['_tuer_auf']
        cur['_tuer_auf'] = None
    if tuer is not None:
        cur['_tuer'] = tuer
    # Reinigung: WorkingMode -> 7
    cln = s.get(V_CLEAN)
    if cur['_clean'] != 7 and cln == 7:
        cur['reinigungen'] += 1
    if cln is not None:
        cur['_clean'] = cln
    # Energie-Integral: nur bei laufender Pumpe (DO7==1; ersatzweise Kessel>=60)
    if prev is not None:
        dt_h = (ts - prev[0]) / 3600.0
        if 0 < dt_h <= 0.2:
            k, r = _t(s, V_KESSEL), _t(s, V_RUECK)
            pumpe = s.get(V_PUMPE)
            an = (pumpe == 1) if pumpe is not None else (k is not None and k >= 60)
            if an and k is not None and r is not None and k > r:
                cur['integral_Kh'] += (k - r) * dt_h
                cur['pumpe_h'] += dt_h
            # O2-Qualitaet nur im aktiven Brennbetrieb (Heizen=1, Regeln=4)
            if mode in (1, 4):
                oi, osv = _t(s, V_O2I, 1000.0), _t(s, V_O2S, 1000.0)
                if oi is not None:
                    cur['o2_zeit_h'] += dt_h
                    if osv is not None:
                        cur['o2_abw_Kh'] += (oi - osv) * dt_h
                    if oi > 10.0:
                        cur['o2_hoch_h'] += dt_h


def _finalisieren(cur):
    cur['dauer_h'] = round((cur['ende'] - cur['start']) / 3600.0, 2)
    energie = LADOMAT_FLOW * C_WASSER * cur['integral_Kh'] / 1000.0   # kWh
    cur['energie_kwh'] = round(energie, 1)
    cur['holz_kg'] = round(energie / WIRKUNGSGRAD / HEIZWERT, 1) if energie > 0 else 0.0
    cur['pumpe_h'] = round(cur['pumpe_h'], 2)
    for k in ('abgas_max', 'kessel_max', 'poben_max', 'punten_max'):
        cur[k] = round(cur[k], 1)
    # O2-Qualitaet (zeitgewichtet ueber den Brennbetrieb): mittlere Abweichung vom Soll + Anteil O2 > 10 %
    z = cur.pop('o2_zeit_h', 0.0)
    cur['o2_abw_avg'] = round(cur.pop('o2_abw_Kh', 0.0) / z, 1) if z > 0 else None
    cur['o2_hoch_pct'] = round(cur.pop('o2_hoch_h', 0.0) / z * 100) if z > 0 else None
    # Puffer-Durchladung: wie weit der untere Fuehler (unten an Puffer 2) den nutzbaren Hub erreicht hat
    cur['durchladung_pct'] = max(0, min(100, round((cur['punten_max'] - T_REF) / (T_VOLL - T_REF) * 100)))
    # Phasen-Zeitpunkte lesbar
    cur['phasen_text'] = {MODE_NAME.get(m, str(m)): _iso(t) for m, t in sorted(cur['phasen'].items(), key=lambda x: x[1])}
    cur['start_iso'], cur['ende_iso'] = _iso(cur['start']), _iso(cur['ende'])
    for k in ('_tuer', '_tuer_auf', '_letztes_nachlegen', '_clean', 'phasen'):
        cur.pop(k, None)


def tagesstatistik(burns):
    """Aggregiert je Kalendertag (nach Startdatum): Anzahl Abbraende, Energie, Holz, Brenndauer."""
    tage = {}
    for b in burns:
        tag = b['start_iso'][:10]
        d = tage.setdefault(tag, {'tag': tag, 'abbraende': 0, 'energie_kwh': 0.0, 'holz_kg': 0.0, 'dauer_h': 0.0})
        d['abbraende'] += 1
        d['energie_kwh'] += b['energie_kwh']
        d['holz_kg'] += b['holz_kg']
        d['dauer_h'] += b['dauer_h']
    for d in tage.values():
        d['energie_kwh'] = round(d['energie_kwh'], 1)
        d['holz_kg'] = round(d['holz_kg'], 1)
        d['dauer_h'] = round(d['dauer_h'], 2)
    return sorted(tage.values(), key=lambda x: x['tag'])


def speichern(burns, pfad):
    daten = {'stand': _iso(datetime.now().timestamp()),
             'konfig': {'ladomat_flow_lh': LADOMAT_FLOW, 'wirkungsgrad': WIRKUNGSGRAD, 'heizwert_kwh_kg': HEIZWERT},
             'abbraende': burns, 'tage': tagesstatistik(burns)}
    tmp = pfad + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(daten, f, ensure_ascii=False, indent=1)
    os.replace(tmp, pfad)
    return daten


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('dateien', nargs='*')
    ap.add_argument('--dir', help='Ordner mit kessel_*.jsonl')
    ap.add_argument('--out', help='Ergebnis als JSON hierhin schreiben')
    a = ap.parse_args()
    pfade = list(a.dateien)
    if a.dir:
        pfade += sorted(glob.glob(os.path.join(a.dir, 'kessel_*.jsonl')))
    if not pfade:
        ap.error('keine Dateien angegeben (Dateien oder --dir)')
    burns = auswerten(pfade)
    for b in burns:
        lauf = ' (laufend)' if b.get('laufend') else ''
        print('=== Abbrand %s -> %s  (%.1f h)%s ===' % (b['start_iso'], b['ende_iso'], b['dauer_h'], lauf))
        print('  Energie: %.1f kWh | Holz ca.: %.1f kg | Pumpe: %.1f h' % (b['energie_kwh'], b['holz_kg'], b['pumpe_h']))
        print('  Spitzen: Abgas %.1f | Kessel %.1f | Puffer oben %.1f | Puffer unten %.1f' %
              (b['abgas_max'], b['kessel_max'], b['poben_max'], b['punten_max']))
        o2a = ('%+.1f %%' % b['o2_abw_avg']) if b.get('o2_abw_avg') is not None else '-'
        print('  Nachlegen: %d (Tueroeffnungen gesamt %d) | Reinigungen: %d' %
              (b['nachlegen'], b.get('tueroeffnungen', 0), b['reinigungen']))
        print('  O2 Oe-Abweichung: %s | Anteil O2>10%%: %s %% | Puffer-Durchladung: %s %%' %
              (o2a, b.get('o2_hoch_pct', '-'), b.get('durchladung_pct', '-')))
        print('  Phasen: ' + ', '.join('%s %s' % (k, v[11:]) for k, v in b['phasen_text'].items()))
    print('\n--- Tagesstatistik ---')
    for d in tagesstatistik(burns):
        print('  %s: %d Abbrand(e), %.1f kWh, %.1f kg Holz, %.1f h' %
              (d['tag'], d['abbraende'], d['energie_kwh'], d['holz_kg'], d['dauer_h']))
    if a.out:
        speichern(burns, a.out)
        print('\ngeschrieben: %s' % a.out)


if __name__ == '__main__':
    main()
