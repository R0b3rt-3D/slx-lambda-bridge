#!/usr/bin/env python3
"""
kessel_web.py - Mikro-Webseite fuer den Rekorder (nur Anzeige, schreibt nie zum Kessel).

  /             Live-Seite (Kopfwerte, Verlaufsdiagramme, interessante Variablen, alle Variablen mit Filter)
  /api/stand    Kopfwerte + interessante Variablen + Verbindungsstatus
  /api/verlauf  Verlauf der Diagrammwerte (seit Tagesbeginn bzw. Start)
  /api/alle     alle Variablen: Wert, Enum-Text, Zeitpunkt der letzten Aenderung, vorheriger Wert
"""
import json, time, threading, collections, os, glob
from urllib.parse import urlparse, parse_qs
from datetime import datetime as _DT
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
try:
    import kessel_abbrand as A
except Exception:
    A = None
OUT_DIR = os.environ.get('OUT_DIR', '/data')
_ab_cache = {'t': 0.0, 'data': None}
_ab_lock = threading.Lock()

# ---- Holz-Einwuerfe (Nutzereingabe, nur NAS-Datei - NICHT zum Kessel) fuer echten Wirkungsgrad ----
# Heizwert atro (kWh/kg, wasserfrei) je Holzart - Quelle LfL Bayern/chemie.de: Laub ~5,0 / Nadel ~5,2.
HOLZ_SORTEN = [
    ('nadel', 'Nadelholz', 5.2),     # Fichte/Kiefer/Tanne/Laerche - pro kg nahezu gleich
    ('laub', 'Laubholz', 5.0),       # Buche/Eiche/Esche/Ahorn - Dichteunterschied zaehlt nur je Volumen
    ('gemischt', 'Gemischt', 5.1),
]
HOLZ_HU = {k: hu for k, _, hu in HOLZ_SORTEN}
HOLZ_LABEL = {k: lab for k, lab, _ in HOLZ_SORTEN}
VERDAMPFUNG = 0.68          # kWh je kg Wasser (Verdampfungswaerme) - Abzug ueber den Wassergehalt
HOLZ_PFAD = os.path.join(OUT_DIR, 'holz_eintraege.json')
_holz_lock = threading.Lock()


def heizwert(sorte, feuchte_pct):
    """Netto-Heizwert kWh/kg bei Wassergehalt feuchte_pct: Hu = atro*(1-w) - 0,68*w."""
    atro = HOLZ_HU.get(sorte, 5.0)
    w = max(0.0, min(0.6, (feuchte_pct or 0) / 100.0))
    return atro * (1 - w) - VERDAMPFUNG * w


def holz_laden():
    try:
        with open(HOLZ_PFAD, encoding='utf-8') as f:
            d = json.load(f)
        return d if isinstance(d, list) else []
    except (OSError, ValueError):
        return []


def holz_speichern(liste):
    tmp = HOLZ_PFAD + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(liste, f, ensure_ascii=False, indent=1)
    os.replace(tmp, HOLZ_PFAD)


def holz_add(kg, sorte, feuchte, ts=None):
    kg = round(max(0.1, min(500.0, float(kg))), 2)               # wirft ValueError bei Unsinn -> 400
    feuchte = round(max(0.0, min(60.0, float(feuchte if feuchte is not None else 20))), 1)
    if sorte not in HOLZ_HU:
        sorte = HOLZ_SORTEN[0][0]
    ts = float(ts) if ts else time.time()
    e = {'id': '%d' % int(ts * 1000), 't': ts, 'kg': kg, 'sorte': sorte, 'feuchte': feuchte}
    with _holz_lock:
        liste = holz_laden()
        liste.append(e)
        holz_speichern(liste)
    return e


def holz_del(eid):
    with _holz_lock:
        liste = holz_laden()
        neu = [e for e in liste if str(e.get('id')) != str(eid)]
        if len(neu) != len(liste):
            holz_speichern(neu)
            return True
    return False


def holz_liste():
    liste = sorted(holz_laden(), key=lambda e: e.get('t', 0), reverse=True)
    return {'sorten': [{'key': k, 'label': lab, 'hu_atro': hu} for k, lab, hu in HOLZ_SORTEN],
            'eintraege': [dict(e, sorte_label=HOLZ_LABEL.get(e['sorte'], e['sorte']),
                               energie_kwh=round(e['kg'] * heizwert(e['sorte'], e['feuchte']), 1))
                          for e in liste]}


def _ts_iso(s):
    return _DT.strptime(s, '%Y-%m-%d %H:%M:%S').timestamp()


def _abbraende_cached():
    """Abbrand-Auswertung aus den JSONL-Dateien, 5 min gecached; schreibt auch OUT_DIR/abbraende.json."""
    if A is None:
        return {'abbraende': [], 'tage': [], 'fehler': 'Modul kessel_abbrand nicht verfuegbar'}
    with _ab_lock:
        now = time.time()
        if _ab_cache['data'] is not None and now - _ab_cache['t'] < 300:
            return _ab_cache['data']
        try:
            pfade = sorted(glob.glob(os.path.join(OUT_DIR, 'kessel_*.jsonl')))
            burns = A.auswerten(pfade)
            data = {'abbraende': list(reversed(burns)), 'tage': list(reversed(A.tagesstatistik(burns)))}
            try:
                A.speichern(burns, os.path.join(OUT_DIR, 'abbraende.json'))
            except OSError:
                pass
        except Exception as e:
            data = {'abbraende': [], 'tage': [], 'fehler': str(e)}
        _ab_cache.update(t=now, data=data)
        return data


def abbraende_daten():
    """Abbrand-Daten + echter Wirkungsgrad aus den gewogenen Holz-Eintraegen (frisch, nicht gecached).
    Wirkungsgrad = geladene Pufferenergie / Brennstoffenergie(gewogenes Holz); Holz je Abbrand nach Zeit zugeordnet."""
    basis = _abbraende_cached()
    if basis.get('fehler'):
        return basis
    eintraege = holz_laden()
    burns = []
    for b in basis.get('abbraende', []):
        b = dict(b)
        try:
            start, ende = _ts_iso(b['start_iso']), _ts_iso(b['ende_iso'])
        except Exception:
            burns.append(b)
            continue
        rel = [e for e in eintraege if start - 3600 <= e.get('t', 0) <= ende + 600]  # Einwurf ab 1h vor Start
        if rel:
            ein = sum(e['kg'] * heizwert(e['sorte'], e['feuchte']) for e in rel)
            b['holz_real_kg'] = round(sum(e['kg'] for e in rel), 1)
            b['brennstoff_kwh'] = round(ein, 1)
            b['wirkungsgrad_pct'] = round(b['energie_kwh'] / ein * 100) if ein > 0 else None
            b['holz_sorten'] = ', '.join(sorted({HOLZ_LABEL.get(e['sorte'], e['sorte']) for e in rel}))
        burns.append(b)
    return {'abbraende': burns, 'tage': basis.get('tage', [])}

# Kopfwerte (Name, Anzeige, Teiler, Einheit) - Temperaturen /10 bestaetigt, Rest roh
KOPF = [
    ('WOODBRICKBURNER1.WOODBOILERMODE', 'Holz-Zustand', None, ''),
    ('BOILERMANAGER1.ACTBOILERSTATE', 'Kessel-Zustand', None, ''),
    ('BOILERMANAGER1.ACTBOILERMODE', 'Kessel-Modus', None, ''),
    ('HZS52101.DI1', 'Fülltür', None, ''),
    ('HZS52101.DO7', 'Kesselpumpe', None, ''),
    ('HZS52101.TEMP1', 'Kessel', 10, '°C'),
    ('BOILERMANAGER1.BOILERTEMPSETVALUE', 'Kessel-Soll', 10, '°C'),
    ('HZS52101.TEMP2', 'Abgas', 10, '°C'),
    ('WOODBRICKBURNER1.EXHAUSTTEMPSETVALUEVISU', 'Abgas-Soll', 10, '°C'),
    ('LAMBDACONTROLLER1.SRESTO2', 'Rest-O2', 1000, '%'),
    ('WOODBRICKBURNER1.O2SETVALUEVISU', 'O2-Soll', 1000, '%'),
    ('EXHAUSTFANCONTROLLER1.FANSPEEDPERCENT', 'Saugzug', 10, '%'),
    ('PRIAIRMANAGER.FANSPEEDPERCENT', 'Primärluft', 10, '%'),
    ('SECAIRMANAGER.FANSPEEDPERCENT', 'Sekundärluft', 10, '%'),
    ('HZS52101.TEMP3', 'Puffer oben', 10, '°C'),
    ('HZS52101.TEMP4', 'Puffer unten', 10, '°C'),
    ('HZS52101.TEMP5', 'Rücklauf', 10, '°C'),
    ('EXCHANGERCLEANING1.TIMEREMAINING', 'Tauscher-Reinigung in', 'zeit', ''),
    ('EXCHANGERCLEANING1.WORKINGMODE', 'Tauscher-Reinigung', None, ''),
    ('HZS52101.DI_STB', 'STB', None, ''),
    ('HZS52101.MOTOR_FUSE', 'Sicherung Motor', None, ''),
    ('HZS52101.MAGNETIC_FUSE', 'Sicherung Magnet', None, ''),
    ('HZS52101.DI9_DCOK', 'Netzteil 24 V', None, ''),
]

# eigene Klartexte fuer Nicht-Enum-Variablen (Index = Rohwert)
TEXTE = {'HZS52101.DI1': ['offen', 'zu'], 'HZS52101.DO7': ['aus', 'an'],
         'HZS52101.DI_STB': ['AUSGELÖST', 'ok'], 'HZS52101.MOTOR_FUSE': ['DEFEKT', 'ok'],
         'HZS52101.MAGNETIC_FUSE': ['DEFEKT', 'ok'], 'HZS52101.DI9_DCOK': ['FEHLER', 'ok'],
         'EXCHANGERCLEANING1.WORKINGMODE': {0: 'Ruhe', 2: 'wartet', 7: 'REINIGT'}}

# Fuer den Lernbetrieb interessante Variablen (roh angezeigt, Skalierung noch offen)
INTERESSANT = [
    'BURNERCONTROLL1.ACTPOWER', 'BURNERCONTROLL1.O2_ACTVALUE', 'BURNERCONTROLL1.O2_SETVALUE',
    'OPERATION_FUEL_SELECTOR1.FUEL', 'BOILERMANAGER1.FUELDOORVISU', 'BOILERMANAGER1.FUELDOORCNT',
    'EXHAUSTFAN.REALFANSPEED', 'EXHAUSTFANCONTROLLER1.FANSPEEDPERCENT', 'SPEEDCNT1.SPEEDRPM',
    'PRIAIRMANAGER.FANSPEEDPERCENT', 'SECAIRMANAGER.FANSPEEDPERCENT',
    'ALARMMANAGER1.SALARM', 'ALARMMANAGER1.SMESSAGE', '_HOTALARMHZS1.BOILERFAILURE',
    'HZS52101.AI_LAMBDA', 'HZS52101.DO_LAMBDA', 'HZS52101.TRIAC', 'HZS52101.AO1',
    'HZS52101.MOTOR_FORWARD', 'HZS52101.MOTOR_BACKWARD',
] + ['HZS52101.DO%d' % i for i in range(1, 10)] + ['HZS52101.DI%d' % i for i in range(1, 9)] + [
    'HZS52101.DI_STB', 'PLC_INFO1.CPUTEMPERATURE',
]

# Diagramme: (Id, Titel, Einheit, [(Name, Beschriftung, Teiler)])
DIAGRAMME = [
    ('temp', 'Temperaturen', '°C', [
        ('HZS52101.TEMP1', 'Kessel', 10), ('HZS52101.TEMP2', 'Abgas', 10),
        ('HZS52101.TEMP3', 'Puffer oben', 10), ('HZS52101.TEMP4', 'Puffer unten', 10),
        ('HZS52101.TEMP5', 'Rücklauf', 10)]),
    ('o2', 'Rest-O2', '%', [('LAMBDACONTROLLER1.SRESTO2', 'Ist', 1000), ('WOODBRICKBURNER1.O2SETVALUEVISU', 'Soll', 1000)]),
    ('luft', 'Luftklappen', '%', [('PRIAIRMANAGER.FANSPEEDPERCENT', 'Primär', 10), ('SECAIRMANAGER.FANSPEEDPERCENT', 'Sekundär', 10)]),
    ('saugzug', 'Saugzug', '%', [('EXHAUSTFANCONTROLLER1.FANSPEEDPERCENT', 'Saugzug', 10)]),
]
DIAGRAMM_NAMEN = sorted({n for _, _, _, s in DIAGRAMME for n, _, _ in s})


# ---- Kennzahlen (grobe Schaetzung aus den 2 Kessel-Fuehlern; genau spaeter ueber 5 Loxone-Fuehler) ----
# Vorgaben Nutzer 2026-12-13: Vorlauf-Soll-Referenz 28 C, Puffer "voll" = 75 C, Abgas-Soll-Band 140..150 C
# (Nutzer hat Soll-Abgas bewusst von ~170 auf ~145-150 gesenkt -> Band konfigurierbar, nicht fest auf 170).
VORLAUF_REF = 28.0          # C, darunter gilt gespeicherte Waerme als nicht nutzbar
PUFFER_VOLL = 75.0          # C, entspricht 100 % Ladezustand
PUFFER_LITER = 3000         # 2x 1500 L in Reihe
C_WASSER = 1.163            # Wh/(L*K)
ABGAS_SOLL_MIN = 140.0      # Teillast
ABGAS_SOLL_MAX = 150.0      # Volllast (aktuelle Nutzer-Konfiguration)


def _clamp(x, lo=0.0, hi=100.0):
    return max(lo, min(hi, x))


def berechne_kennzahlen(werte):
    """Liefert zusaetzliche berechnete Kacheln (Leistung %, Ladezustand %, gespeicherte Energie kWh)."""
    def skal(name, div):
        v = werte.get(name)
        return None if v is None or v <= -3000 else v / div

    tiles = []
    abgas_soll = skal('WOODBRICKBURNER1.EXHAUSTTEMPSETVALUEVISU', 10)
    holz = werte.get('WOODBRICKBURNER1.WOODBOILERMODE')
    brennt = isinstance(holz, int) and holz in (1, 2, 3, 4, 5)   # Heizen..Ausbrennen
    # Band bevorzugt aus den Firmware-Parametern (P_EXHAUSTTEMPMIN/MAX), sonst Konstanten.
    amin = skal('WOODBRICKBURNER1.P_EXHAUSTTEMPMIN', 10)
    amax = skal('WOODBRICKBURNER1.P_EXHAUSTTEMPMAX', 10)
    amin = ABGAS_SOLL_MIN if amin is None else amin
    amax = ABGAS_SOLL_MAX if amax is None or amax <= amin else amax
    if abgas_soll is not None:
        p = _clamp((abgas_soll - amin) / (amax - amin) * 100)
        tiles.append({'name': '#LEISTUNG', 'label': 'Leistung (ca.)',
                      'wert': round(p) if brennt else 0, 'roh': None, 'text': None,
                      'einheit': '%', 'seit': None})

    oben = skal('HZS52101.TEMP3', 10)      # Puffer 1 oben
    unten = skal('HZS52101.TEMP4', 10)     # Puffer 2 unten (kaltes Reihen-Ende)
    if oben is not None and unten is not None:
        spanne = PUFFER_VOLL - VORLAUF_REF
        n_oben = _clamp((oben - VORLAUF_REF) / spanne * 100) / 100
        n_unten = _clamp((unten - VORLAUF_REF) / spanne * 100) / 100
        ladung = (n_oben + n_unten) / 2                      # grobe 2-Punkt-Naeherung
        e_max = PUFFER_LITER * C_WASSER * spanne / 1000.0    # kWh bei 100 %
        tiles.append({'name': '#PUFFER_PROZENT', 'label': 'Puffer-Ladung (grob)',
                      'wert': round(ladung * 100), 'roh': None, 'text': None, 'einheit': '%', 'seit': None})
        tiles.append({'name': '#PUFFER_KWH', 'label': 'Gesp. Energie (grob)',
                      'wert': round(ladung * e_max), 'roh': None, 'text': None, 'einheit': 'kWh', 'seit': None})
    return tiles


def skaliert(v, div):
    if v is None:
        return None
    if div == 'zeit':                      # gepackte Zeit: Byte3=h, Byte2=min, Byte1=s
        return '%02d:%02d:%02d' % ((v >> 24) & 0xff, (v >> 16) & 0xff, (v >> 8) & 0xff)
    if div:
        return None if v <= -3000 else round(v / div, 1)
    return v


class Stand:
    """Gemeinsamer Zustand zwischen Rekorder-Schleife und Webserver."""
    def __init__(self, intervall):
        self.lock = threading.Lock()
        self.intervall = intervall
        self.meta, self.werte, self.zeit = {}, {}, None
        self.aenderung, self.vorher = {}, {}
        self.verbunden, self.fehler = False, ''
        self.verlauf = collections.deque(maxlen=int(26 * 3600 / max(intervall, 1)) + 10)

    def setze_meta(self, meta):
        with self.lock:
            self.meta = meta

    def neue_werte(self, w, ts=None, live=True):
        ts = ts or time.time()
        with self.lock:
            for k, v in w.items():
                alt = self.werte.get(k)
                if k in self.werte and alt != v:
                    self.aenderung[k], self.vorher[k] = ts, alt
                elif k not in self.werte:
                    self.aenderung.setdefault(k, None)
            self.werte.update(w)
            self.zeit = ts
            if live:
                self.verbunden, self.fehler = True, ''
            self.verlauf.append((ts, [self.werte.get(n) for n in DIAGRAMM_NAMEN]))

    def getrennt(self, text):
        with self.lock:
            self.verbunden, self.fehler = False, text

    def _text(self, name, v):
        t = TEXTE.get(name)
        if isinstance(t, dict) and v in t:
            return t[v]
        e = (t if isinstance(t, list) else None) or self.meta.get(name, {}).get('enum')
        if e and isinstance(v, int) and 0 <= v < len(e):
            return e[v]
        return None

    def stand(self):
        with self.lock:
            kopf = []
            for n, label, div, unit in KOPF:
                v = self.werte.get(n)
                kopf.append({'name': n, 'label': label, 'wert': skaliert(v, div), 'roh': v,
                             'text': self._text(n, v), 'einheit': unit, 'seit': self.aenderung.get(n)})
            kopf.extend(berechne_kennzahlen(self.werte))
            inter = [{'name': n, 'wert': self.werte.get(n), 'text': self._text(n, self.werte.get(n)),
                      'seit': self.aenderung.get(n), 'vorher': self.vorher.get(n)}
                     for n in INTERESSANT if n in self.werte]
            return {'zeit': self.zeit, 'jetzt': time.time(), 'intervall': self.intervall,
                    'verbunden': self.verbunden, 'fehler': self.fehler, 'anzahl': len(self.werte),
                    'kopf': kopf, 'interessant': inter}

    def verlauf_json(self):
        with self.lock:
            pts = list(self.verlauf)
        idx = {n: i for i, n in enumerate(DIAGRAMM_NAMEN)}
        out = {'t': [p[0] for p in pts], 'diagramme': []}
        for did, titel, unit, serien in DIAGRAMME:
            out['diagramme'].append({'id': did, 'titel': titel, 'einheit': unit, 'serien': [
                {'label': lab, 'werte': [skaliert(p[1][idx[n]], div) for p in pts]} for n, lab, div in serien]})
        return out

    def alle(self):
        with self.lock:
            return [{'n': n, 'v': v, 'x': self._text(n, v), 's': self.aenderung.get(n), 'p': self.vorher.get(n)}
                    for n, v in sorted(self.werte.items())]


def _ts_web(s):
    return _DT.strptime(s, '%Y-%m-%dT%H:%M:%S').timestamp()


def _verlauf_dateien(von):
    """kessel_*.jsonl, die Daten ab 'von' (unix s) enthalten koennen - nach Dateidatum vorgefiltert."""
    pfade = []
    for p in sorted(glob.glob(os.path.join(OUT_DIR, 'kessel_*.jsonl'))):
        if von <= 0:
            pfade.append(p)
            continue
        try:
            tag_ende = _DT.strptime(os.path.basename(p)[7:17], '%Y-%m-%d').timestamp() + 86400
        except ValueError:
            pfade.append(p)
            continue
        if tag_ende >= von:
            pfade.append(p)
    return pfade


def verlauf_aus_dateien(von, bis, max_punkte=800):
    """Verlauf der Diagrammwerte aus den JSONL-Dateien fuer [von,bis] (unix s), auf max_punkte verdichtet.
    Jede Tagesdatei beginnt mit einem Voll-Stand, daher genuegt die Datei ab 'von' fuer korrekte Werte."""
    idx = {n: i for i, n in enumerate(DIAGRAMM_NAMEN)}
    cur = [None] * len(DIAGRAMM_NAMEN)
    roh = []
    for p in _verlauf_dateien(von):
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
                for n in DIAGRAMM_NAMEN:
                    if n in w:
                        cur[idx[n]] = w[n]
                try:
                    ts = _ts_web(o['t'])
                except Exception:
                    continue
                if ts < von:
                    continue
                if ts > bis:
                    break
                roh.append((ts, list(cur)))
    if len(roh) > max_punkte and bis > von:        # auf <= max_punkte verdichten (letzter Wert je Zeit-Eimer)
        schritt = (bis - von) / max_punkte
        eimer = {}
        for ts, vals in roh:
            eimer[int((ts - von) / schritt)] = (ts, vals)
        roh = [eimer[k] for k in sorted(eimer)]
    out = {'t': [r[0] for r in roh], 'diagramme': []}
    for did, titel, unit, serien in DIAGRAMME:
        out['diagramme'].append({'id': did, 'titel': titel, 'einheit': unit, 'serien': [
            {'label': lab, 'werte': [skaliert(r[1][idx[n]], div) for r in roh]} for n, lab, div in serien]})
    return out


class Handler(BaseHTTPRequestHandler):
    stand = None

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype):
        b = body.encode('utf-8') if isinstance(body, str) else body
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(b)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        p = self.path.split('?')[0]
        try:
            if p in ('/', '/index.html'):
                return self._send(200, SEITE, 'text/html; charset=utf-8')
            if p == '/api/verlauf':
                q = parse_qs(urlparse(self.path).query)
                von, bis = q.get('von'), q.get('bis')
                daten = (verlauf_aus_dateien(float(von[0]), float(bis[0])) if von and bis
                         else self.stand.verlauf_json())      # ohne von/bis: Live-Ringpuffer (~26 h)
                return self._send(200, json.dumps(daten, ensure_ascii=False, separators=(',', ':')),
                                  'application/json; charset=utf-8')
            f = {'/api/stand': self.stand.stand, '/api/holz': holz_liste,
                 '/api/alle': self.stand.alle, '/api/abbraende': abbraende_daten}.get(p)
            if f:
                return self._send(200, json.dumps(f(), ensure_ascii=False, separators=(',', ':')),
                                  'application/json; charset=utf-8')
            self._send(404, 'nicht gefunden', 'text/plain; charset=utf-8')
        except Exception as e:
            self._send(500, str(e), 'text/plain; charset=utf-8')

    def do_POST(self):
        """Nur Nutzereingaben in NAS-Dateien (Holz-Einwuerfe) - schreibt NIE zum Kessel."""
        p = self.path.split('?')[0]
        try:
            ln = int(self.headers.get('Content-Length', 0) or 0)
            if ln > 10000:
                return self._send(413, 'zu gross', 'text/plain; charset=utf-8')
            daten = json.loads(self.rfile.read(ln).decode('utf-8')) if ln else {}
            if p == '/api/holz':
                e = holz_add(daten.get('kg'), daten.get('sorte'), daten.get('feuchte'), daten.get('t'))
                return self._send(200, json.dumps({'ok': True, 'eintrag': e}), 'application/json; charset=utf-8')
            if p == '/api/holz/del':
                return self._send(200, json.dumps({'ok': holz_del(daten.get('id'))}), 'application/json; charset=utf-8')
            self._send(404, 'nicht gefunden', 'text/plain; charset=utf-8')
        except (ValueError, TypeError) as e:
            self._send(400, 'ungueltige Eingabe: ' + str(e), 'text/plain; charset=utf-8')
        except Exception as e:
            self._send(500, str(e), 'text/plain; charset=utf-8')


def starten(stand, port):
    Handler.stand = stand
    srv = ThreadingHTTPServer(('0.0.0.0', port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


SEITE = r'''<!DOCTYPE html>
<html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Holzkessel live</title>
<style>
.viz-root{color-scheme:light;--bg:#f6f6f6;--surface-1:#fff;--text-primary:#191919;--text-secondary:#666;--grid:#e6e6e6;--line:#d0d0d0;
 --hl:#fff4cc;--good:#008a17;--bad:#d03b3b;
 --series-1:#257de0;--series-2:#f47230;--series-3:#00b894;--series-4:#f2a600;--series-5:#ee7fac}
@media (prefers-color-scheme:dark){.viz-root{color-scheme:dark;--bg:#111;--surface-1:#191919;--text-primary:#efefef;--text-secondary:#9c9c9c;
 --grid:#2c2c2c;--line:#3a3a3a;--hl:#3a3216;--good:#0aac23;--bad:#eb6263;
 --series-1:#338ced;--series-2:#e76624;--series-3:#00a888;--series-4:#d28e05;--series-5:#e24d8b}}
*{box-sizing:border-box}
body{margin:0;font:14px/1.4 system-ui,-apple-system,Segoe UI,sans-serif}
.viz-root{background:var(--bg);color:var(--text-primary);min-height:100vh;padding:16px;max-width:1300px;margin:0 auto}
h1{font-size:20px;margin:0 0 4px}h2{font-size:15px;margin:0 0 8px;font-weight:600}
.sub{color:var(--text-secondary);font-size:13px}
.status{display:inline-flex;align-items:center;gap:6px}.dot{width:10px;height:10px;border-radius:50%}
.card{background:var(--surface-1);border:1px solid var(--line);border-radius:8px;padding:12px;margin-top:12px}
.tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:8px;margin-top:12px}
.tile{background:var(--surface-1);border:1px solid var(--line);border-radius:8px;padding:10px}
.tile .l{color:var(--text-secondary);font-size:12px}.tile .v{font-size:22px;font-weight:600;font-variant-numeric:tabular-nums}
.tile .v.t{font-size:15px;word-break:break-all}.tile .s{color:var(--text-secondary);font-size:11px}
.tile.neu,tr.neu td{background:var(--hl)}
.charts{display:grid;grid-template-columns:1fr;gap:12px}
@media(min-width:900px){.charts .klein{display:grid;grid-template-columns:repeat(3,1fr);gap:12px}}
.chart{position:relative}.chart svg{width:100%;height:auto;display:block}
.legend{display:flex;flex-wrap:wrap;gap:12px;font-size:12px;color:var(--text-secondary);margin-bottom:4px}
.legend span{display:inline-flex;align-items:center;gap:5px}.legend i{width:14px;height:3px;border-radius:2px;display:inline-block}
.tip{position:absolute;pointer-events:none;background:var(--surface-1);border:1px solid var(--line);border-radius:6px;padding:6px 8px;font-size:12px;
 box-shadow:0 2px 8px rgba(0,0,0,.15);display:none;white-space:nowrap;z-index:2}
.tip i{width:10px;height:3px;display:inline-block;margin-right:5px;vertical-align:middle;border-radius:2px}
table{border-collapse:collapse;width:100%;font-size:13px;font-variant-numeric:tabular-nums}
th,td{text-align:left;padding:3px 8px;border-bottom:1px solid var(--grid)}th{color:var(--text-secondary);font-weight:500;position:sticky;top:0;background:var(--surface-1)}
td.num{text-align:right}.scroll{max-height:520px;overflow:auto}
.row{display:flex;flex-wrap:wrap;gap:12px;align-items:center;margin-bottom:8px}
input[type=search]{padding:5px 8px;border:1px solid var(--line);border-radius:6px;background:var(--bg);color:var(--text-primary);min-width:240px}
select{padding:4px;border:1px solid var(--line);border-radius:6px;background:var(--bg);color:var(--text-primary)}
.mono{font-family:ui-monospace,Consolas,monospace;font-size:12px}
</style></head>
<body><div class="viz-root">
<h1>Holzkessel – Live-Werte</h1>
<div class="sub"><span class="status"><span class="dot" id="dot"></span><span id="st">lade …</span></span> · nur lesend · Seite aktualisiert alle 5 s</div>

<div class="tiles" id="kopf"></div>

<div class="card charts">
 <div><div class="row"><h2 style="margin:0">Verlauf</h2>
  <label class="sub">Zeitraum <select id="span">
   <option value="3600">1 Std</option><option value="10800" selected>3 Std</option>
   <option value="21600">6 Std</option><option value="43200">12 Std</option><option value="86400">24 Std</option>
   <option value="259200">3 Tage</option><option value="604800">7 Tage</option><option value="2592000">30 Tage</option>
   <option value="all">alles</option><option value="custom">benutzerdefiniert …</option></select></label>
  <label class="sub" id="cust" style="display:none">von <input type="datetime-local" id="von"> bis <input type="datetime-local" id="bis">
   <button type="button" id="go">anzeigen</button></label></div>
  <div class="chart" id="c-temp"></div></div>
 <div class="klein"><div class="chart" id="c-o2"></div><div class="chart" id="c-saugzug"></div><div class="chart" id="c-luft"></div></div>
</div>

<div class="card"><h2>Weitere Variablen (Rohwerte)</h2>
 <div class="scroll" style="max-height:none"><table><thead><tr><th>Variable</th><th class="num">Wert</th><th>Text</th><th class="num">vorher</th><th>geändert</th></tr></thead>
 <tbody id="inter"></tbody></table></div></div>

<div class="card"><h2>Holz-Einwurf wiegen (für echten Wirkungsgrad)</h2>
 <div class="sub">Holz vor dem Einlegen wiegen und hier eintragen. Daraus wird je Abbrand η = geladene Pufferenergie ÷ Brennstoffenergie berechnet. Speichert nur auf der NAS – nichts am Kessel.</div>
 <div class="row" style="margin-top:8px">
  <label class="sub">Gewicht <input type="number" id="h-kg" min="0.1" step="0.1" style="width:90px"> kg</label>
  <label class="sub">Holzart <select id="h-sorte"></select></label>
  <label class="sub" title="lufttrocken 2+ Jahre ~15–20 %, 1 Jahr ~25–30 %, frisch geschlagen ~50 %">Wassergehalt <input type="number" id="h-feuchte" min="0" max="60" step="1" value="20" style="width:60px"> %</label>
  <label class="sub">Zeit <input type="datetime-local" id="h-zeit"></label>
  <button type="button" id="h-add">Holz eintragen</button>
  <span class="sub" id="h-msg"></span></div>
 <div class="sub" id="h-eff" style="margin-top:6px"></div>
 <div class="scroll" style="max-height:220px;margin-top:8px"><table><thead><tr><th>Zeit</th><th class="num">kg</th><th>Holzart</th><th class="num">Wasser</th><th class="num">Energie</th><th></th></tr></thead>
 <tbody id="h-liste"></tbody></table></div></div>

<div class="card"><h2>Abbrände</h2>
 <div class="sub" id="ab-info">lade …</div>
 <div class="scroll" style="max-height:none"><table><thead><tr><th>Start</th><th class="num">Dauer</th><th class="num">Energie</th><th class="num">Holz ca.</th><th class="num">Holz gew.</th><th class="num">η (echt)</th><th class="num">Abgas max</th><th class="num">O2 Ø-Abw.</th><th class="num">O2&gt;10 %</th><th class="num">Puffer o/u</th><th class="num">Durchlad.</th><th class="num">Nachl.</th><th class="num">Reinig.</th></tr></thead>
 <tbody id="ab-liste"></tbody></table></div>
 <h2 style="margin-top:14px">Tagesstatistik</h2>
 <div class="scroll" style="max-height:none"><table><thead><tr><th>Tag</th><th class="num">Abbrände</th><th class="num">Energie</th><th class="num">Holz ca.</th><th class="num">Brenndauer</th></tr></thead>
 <tbody id="ab-tage"></tbody></table></div></div>

<div class="card"><h2>Alle Variablen</h2>
 <div class="row"><input type="search" id="filter" placeholder="Filter, z. B. Burner, Fan, Door …">
  <label class="sub">nur geändert in den letzten <select id="nur"><option value="0">– alle –</option><option value="60">1 min</option>
  <option value="300" selected>5 min</option><option value="900">15 min</option><option value="3600">1 h</option></select></label>
  <span class="sub" id="anz"></span></div>
 <div class="scroll"><table><thead><tr><th>Variable</th><th class="num">Wert</th><th>Text</th><th class="num">vorher</th><th>geändert</th></tr></thead>
 <tbody id="alle"></tbody></table></div></div>
</div>
<script>
const $=id=>document.getElementById(id);
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const fmtT=t=>t?new Date(t*1000).toLocaleTimeString('de-DE'):'–';
const fmtN=v=>v==null?'–':(typeof v==='number'?v.toLocaleString('de-DE'):v);
let jetzt=0,intervall=10,datenZeit=null,gezeichnet=null;
const neu=s=>s&&jetzt-s<=intervall*1.5;
function ago(s){if(!s)return '–';const d=Math.round(jetzt-s);return d<90?`vor ${d} s`:d<5400?`vor ${Math.round(d/60)} min`:fmtT(s)}

async function stand(){
 const r=await fetch('api/stand');const d=await r.json();jetzt=d.jetzt;intervall=d.intervall;datenZeit=d.zeit;
 const alt=d.zeit?Math.round(d.jetzt-d.zeit):null, ok=d.verbunden&&alt!=null&&alt<d.intervall*3;
 $('dot').style.background=ok?'var(--good)':'var(--bad)';
 $('st').textContent=(ok?'verbunden':'KEINE DATEN'+(d.fehler?': '+d.fehler:''))+` · Stand ${fmtT(d.zeit)}`+(alt!=null?` (vor ${alt} s)`:'')+` · ${d.anzahl} Variablen · Abfrage alle ${d.intervall} s`;
 $('kopf').innerHTML=d.kopf.map(k=>{const txt=k.text!=null;
  return `<div class="tile${neu(k.seit)?' neu':''}" title="${esc(k.name)} = ${esc(k.roh)}"><div class="l">${esc(k.label)}</div>
  <div class="v${txt?' t':''}">${txt?esc(k.text):fmtN(k.wert)+(k.wert!=null&&k.einheit?' '+k.einheit:'')}</div>
  <div class="s">${txt?'Nr. '+k.roh+' · ':''}geändert ${ago(k.seit)}</div></div>`}).join('');
 $('inter').innerHTML=d.interessant.map(v=>`<tr class="${neu(v.seit)?'neu':''}"><td class="mono">${esc(v.name)}</td><td class="num">${fmtN(v.wert)}</td>
  <td>${esc(v.text)}</td><td class="num">${fmtN(v.vorher)}</td><td>${ago(v.seit)}</td></tr>`).join('');
}

async function alle(){
 const d=await (await fetch('api/alle')).json();const f=$('filter').value.trim().toUpperCase(),nur=+$('nur').value;
 let l=d.filter(v=>(!f||v.n.includes(f)||(v.x||'').toUpperCase().includes(f))&&(!nur||(v.s&&jetzt-v.s<=nur)));
 l.sort((a,b)=>(b.s||0)-(a.s||0)||a.n.localeCompare(b.n));
 $('anz').textContent=`${l.length} von ${d.length}`;
 $('alle').innerHTML=l.slice(0,600).map(v=>`<tr class="${neu(v.s)?'neu':''}"><td class="mono">${esc(v.n)}</td><td class="num">${fmtN(v.v)}</td>
  <td>${esc(v.x)}</td><td class="num">${fmtN(v.p)}</td><td>${ago(v.s)}</td></tr>`).join('');
}

const COL=['var(--series-1)','var(--series-2)','var(--series-3)','var(--series-4)','var(--series-5)'];
function chart(el,dg,t,gross){
 const W=gross?1200:400,H=gross?300:160,m={l:44,r:12,t:8,b:22};
 const iw=W-m.l-m.r,ih=H-m.t-m.b;
 let all=[];dg.serien.forEach(s=>s.werte.forEach(v=>{if(v!=null)all.push(v)}));
 let html=`<h2 style="font-size:13px">${esc(dg.titel)}${dg.einheit?' ('+dg.einheit+')':''}</h2>`;
 if(dg.serien.length>1)html+='<div class="legend">'+dg.serien.map((s,i)=>`<span><i style="background:${COL[i]}"></i>${esc(s.label)}</span>`).join('')+'</div>';
 if(t.length<2||!all.length){el.innerHTML=html+'<div class="sub">noch zu wenig Daten</div>';return}
 let lo=Math.min(...all),hi=Math.max(...all);if(hi-lo<1){lo-=1;hi+=1}
 const pad=(hi-lo)*0.08;lo-=pad;hi+=pad;
 const t0=t[0],t1=t[t.length-1],X=x=>m.l+(x-t0)/(t1-t0||1)*iw,Y=y=>m.t+(hi-y)/(hi-lo)*ih;
 const step=nice((hi-lo)/4);let g='';
 for(let y=Math.ceil(lo/step)*step;y<=hi;y+=step)g+=`<line x1="${m.l}" x2="${W-m.r}" y1="${Y(y)}" y2="${Y(y)}" stroke="var(--grid)"/><text x="${m.l-6}" y="${Y(y)+4}" text-anchor="end" font-size="11" fill="var(--text-secondary)">${+y.toFixed(1)}</text>`;
 const sp=t1-t0,fx=x=>{const D=new Date(x*1000);return sp>=172800?D.toLocaleString('de-DE',{day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit'}):sp<900?D.toLocaleTimeString('de-DE'):D.toLocaleTimeString('de-DE',{hour:'2-digit',minute:'2-digit'})};
 const nT=gross?(sp>=172800?4:6):3;for(let i=0;i<=nT;i++){const x=t0+(t1-t0)*i/nT;g+=`<text x="${X(x)}" y="${H-6}" text-anchor="${i==0?'start':i==nT?'end':'middle'}" font-size="11" fill="var(--text-secondary)">${fx(x)}</text>`}
 let p='';dg.serien.forEach((s,i)=>{let d='',pen=false;s.werte.forEach((v,j)=>{if(v==null){pen=false;return}d+=(pen?'L':'M')+X(t[j]).toFixed(1)+','+Y(v).toFixed(1);pen=true});
  p+=`<path d="${d}" fill="none" stroke="${COL[i]}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>`});
 el.innerHTML=html+`<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(dg.titel)}">${g}${p}<line class="xh" y1="${m.t}" y2="${m.t+ih}" stroke="var(--text-secondary)" stroke-dasharray="3 3" visibility="hidden"/><g class="mk"></g><rect x="${m.l}" y="${m.t}" width="${iw}" height="${ih}" fill="transparent"/></svg><div class="tip"></div>`;
 const svg=el.querySelector('svg'),tip=el.querySelector('.tip'),xh=svg.querySelector('.xh'),mk=svg.querySelector('.mk');
 svg.onpointermove=e=>{const r=svg.getBoundingClientRect(),sx=(e.clientX-r.left)/r.width*W;if(sx<m.l||sx>W-m.r){svg.onpointerleave();return}
  const tt=t0+(sx-m.l)/iw*(t1-t0);let j=0,b=1e18;t.forEach((v,k)=>{const dd=Math.abs(v-tt);if(dd<b){b=dd;j=k}});
  const x=X(t[j]);xh.setAttribute('x1',x);xh.setAttribute('x2',x);xh.setAttribute('visibility','visible');
  mk.innerHTML=dg.serien.map((s,i)=>s.werte[j]==null?'':`<circle cx="${x}" cy="${Y(s.werte[j])}" r="4" fill="${COL[i]}" stroke="var(--surface-1)" stroke-width="2"/>`).join('');
  tip.innerHTML=`<b>${fx(t[j])}</b><br>`+dg.serien.map((s,i)=>`<i style="background:${COL[i]}"></i>${esc(s.label)}: ${fmtN(s.werte[j])}${dg.einheit?' '+dg.einheit:''}`).join('<br>');
  tip.style.display='block';const px=(x/W)*r.width,left=px+12+tip.offsetWidth>r.width?px-tip.offsetWidth-12:px+12;tip.style.left=left+'px';tip.style.top='30px'};
 svg.onpointerleave=()=>{xh.setAttribute('visibility','hidden');mk.innerHTML='';tip.style.display='none'};
}
function nice(x){const p=Math.pow(10,Math.floor(Math.log10(x))),f=x/p;return (f<=1?1:f<=2?2:f<=5?5:10)*p}

let langModus=false;
const jetztS=()=>jetzt||Math.floor(Date.now()/1000);
async function verlauf(){
 const sel=$('span').value;let url='api/verlauf',slice=0;langModus=false;
 if(sel==='custom'){                       // freie Wahl ueber von/bis
  const v=Date.parse($('von').value)/1000,b=Date.parse($('bis').value)/1000;
  if(!(v>0)||!(b>0)||b<=v){return}
  url='api/verlauf?von='+Math.floor(v)+'&bis='+Math.ceil(b);langModus=true;
 }else if(sel==='all'){url='api/verlauf?von=0&bis='+jetztS();langModus=true;}
 else{const span=+sel;if(span>93600){const bis=jetztS();url='api/verlauf?von='+(bis-span)+'&bis='+bis;langModus=true;}else{slice=span;}}
 const d=await (await fetch(url)).json();   // langModus: aus den JSONL-Dateien (bis 800 Punkte), sonst Live-Ringpuffer
 let i0=0;if(slice&&d.t.length){const g=d.t[d.t.length-1]-slice;while(i0<d.t.length&&d.t[i0]<g)i0++}
 const t=d.t.slice(i0);
 d.diagramme.forEach(dg=>{dg.serien.forEach(s=>s.werte=s.werte.slice(i0));chart($('c-'+dg.id),dg,t,dg.id==='temp')});
}
async function abbraende(){
 try{const d=await (await fetch('api/abbraende')).json();
  $('ab-liste').innerHTML=(d.abbraende||[]).map(b=>`<tr><td>${esc(b.start_iso)}${b.laufend?' <span class="sub">(läuft)</span>':''}</td>
   <td class="num">${b.dauer_h} h</td><td class="num">${fmtN(b.energie_kwh)} kWh</td><td class="num">${fmtN(b.holz_kg)} kg</td>
   <td class="num">${b.holz_real_kg==null?'–':fmtN(b.holz_real_kg)+' kg'}</td>
   <td class="num">${b.wirkungsgrad_pct==null?'–':'<b>'+b.wirkungsgrad_pct+' %</b>'}</td>
   <td class="num">${fmtN(b.abgas_max)}</td>
   <td class="num">${b.o2_abw_avg==null?'–':(b.o2_abw_avg>0?'+':'')+fmtN(b.o2_abw_avg)+' %'}</td>
   <td class="num">${b.o2_hoch_pct==null?'–':b.o2_hoch_pct+' %'}</td>
   <td class="num">${fmtN(b.poben_max)}/${fmtN(b.punten_max)}</td>
   <td class="num">${b.durchladung_pct==null?'–':b.durchladung_pct+' %'}</td>
   <td class="num">${b.nachlegen}</td><td class="num">${b.reinigungen}</td></tr>`).join('')||'<tr><td colspan="13" class="sub">noch keine Abbrände aufgezeichnet</td></tr>';
  $('ab-tage').innerHTML=(d.tage||[]).map(t=>`<tr><td>${esc(t.tag)}</td><td class="num">${t.abbraende}</td>
   <td class="num">${fmtN(t.energie_kwh)} kWh</td><td class="num">${fmtN(t.holz_kg)} kg</td><td class="num">${t.dauer_h} h</td></tr>`).join('');
  $('ab-info').textContent=d.fehler?('Hinweis: '+d.fehler):'Energie = Ladomat-Durchfluss × Spreizung (Stufe 1 ~560 L/h), Holz: Nadelholz ~20 %, η 85 %; O2 Ø-Abw = mittl. Abweichung vom O2-Soll im Brennbetrieb (höher = mehr Luftüberschuss); Durchlad = wie weit der untere Pufferfühler den nutzbaren Hub (28→75 °C) erreichte; Nachl entprellt (Tür ≥60 s, erst ab 6 h Brenndauer, Abstand ≥1 h)';
 }catch(e){$('ab-info').textContent='Abbrände: '+e}
}
let huAtro={};
const huEff=(sorte,feuchte)=>{const a=huAtro[sorte]||5.0,w=Math.max(0,Math.min(0.6,(feuchte||0)/100));return a*(1-w)-0.68*w};
function updateEff(){const s=$('h-sorte').value,f=parseFloat($('h-feuchte').value),kg=parseFloat($('h-kg').value),hu=huEff(s,f);
 let t=`Heizwert bei ${isNaN(f)?'?':f} % Wasser: ~${hu.toFixed(2).replace('.',',')} kWh/kg (atro ${(huAtro[s]||'').toString().replace('.',',')})`;
 if(kg>0)t+=` · ${String(kg).replace('.',',')} kg = ${(kg*hu).toFixed(1).replace('.',',')} kWh Brennstoffenergie`;
 $('h-eff').textContent=t;}
async function holzLaden(){
 try{const d=await (await fetch('api/holz')).json();const sel=$('h-sorte');
  huAtro={};(d.sorten||[]).forEach(s=>huAtro[s.key]=s.hu_atro);
  if(!sel.options.length){sel.innerHTML=(d.sorten||[]).map(s=>`<option value="${esc(s.key)}">${esc(s.label)}</option>`).join('');if([...sel.options].some(o=>o.value==='nadel'))sel.value='nadel';}
  updateEff();
  $('h-liste').innerHTML=(d.eintraege||[]).map(e=>`<tr><td>${new Date(e.t*1000).toLocaleString('de-DE')}</td>
   <td class="num">${fmtN(e.kg)}</td><td>${esc(e.sorte_label)}</td><td class="num">${fmtN(e.feuchte)} %</td>
   <td class="num">${fmtN(e.energie_kwh)} kWh</td>
   <td class="num"><button type="button" class="h-del" data-id="${esc(e.id)}">löschen</button></td></tr>`).join('')||'<tr><td colspan="6" class="sub">noch keine Einträge</td></tr>';
  document.querySelectorAll('.h-del').forEach(b=>b.onclick=async()=>{await fetch('api/holz/del',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:b.dataset.id})});await holzLaden();await abbraende();});
 }catch(e){$('h-msg').textContent='Holz: '+e}
}
async function holzEintragen(){
 const kg=parseFloat($('h-kg').value);if(!(kg>0)){$('h-msg').textContent='Bitte Gewicht eingeben';return}
 const body={kg:kg,sorte:$('h-sorte').value,feuchte:parseFloat($('h-feuchte').value)};
 const z=$('h-zeit').value;if(z)body.t=Date.parse(z)/1000;
 const r=await fetch('api/holz',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
 if(r.ok){$('h-msg').textContent='gespeichert';$('h-kg').value='';await holzLaden();await abbraende()}else{$('h-msg').textContent='Fehler: '+await r.text()}
}
async function zyklus(){try{await stand();await alle();if(!langModus&&datenZeit!==gezeichnet){gezeichnet=datenZeit;await verlauf()}}catch(e){$('st').textContent='Seite: '+e;$('dot').style.background='var(--bad)'}}
$('filter').oninput=alle;$('nur').onchange=alle;
const padL=x=>String(x).padStart(2,'0'),dtLocal=x=>x.getFullYear()+'-'+padL(x.getMonth()+1)+'-'+padL(x.getDate())+'T'+padL(x.getHours())+':'+padL(x.getMinutes());
$('span').onchange=()=>{const c=$('span').value==='custom';$('cust').style.display=c?'':'none';
 if(c){if(!$('bis').value){const n=new Date();$('bis').value=dtLocal(n);$('von').value=dtLocal(new Date(n-864e5))}}else verlauf()};
$('go').onclick=verlauf;
$('h-add').onclick=holzEintragen;$('h-zeit').value=dtLocal(new Date());
['h-kg','h-sorte','h-feuchte'].forEach(id=>$(id).addEventListener('input',updateEff));
zyklus();setInterval(zyklus,5000);
abbraende();setInterval(abbraende,300000);
holzLaden();
</script></body></html>
'''
