#!/usr/bin/env python3
"""
kessel_recorder.py - zeichnet ALLE Visu-Variablen des Attack-SLX-Kessels auf (strikt read-only, nur GETVARADR/GETDATA).

Ausgabe: OUT_DIR/kessel_YYYY-MM-DD.jsonl, eine JSON-Zeile je Eintrag:
  {"t": "...", "art": "meta", "vars": {name: {"typ": "0e", "enum": [...]}}}   (Typ/Enum-Texte, bei Dateibeginn/Neuverbindung)
  {"t": "...", "art": "voll", "werte": {name: wert, ...}}                    (kompletter Stand)
  {"t": "...", "art": "delta", "werte": {name: wert, ...}}                   (nur geaenderte Werte)
  {"t": "...", "art": "fehler", "text": "..."}
Umgebungsvariablen: KESSEL_HOST (Pflicht, IP/Hostname des Kessels), KESSEL_PORT (1954), INTERVAL_SEC (30),
OUT_DIR (/data), WEB_PORT (8090, 0 = aus) - Live-Webseite siehe kessel_web.py
"""
import os, json, time, struct, collections, logging
import lslonline as L
import kessel_web as W

E = os.environ.get


def pflicht(name):
    v = os.environ.get(name)
    if not v:
        raise SystemExit("Umgebungsvariable %s fehlt (IP/Hostname des Kessels, z. B. KESSEL_HOST=192.0.2.10)" % name)
    return v


HOST, PORT = pflicht('KESSEL_HOST'), int(E('KESSEL_PORT', '1954'))
INTERVAL = float(E('INTERVAL_SEC', '30'))
OUT_DIR = E('OUT_DIR', '/data')
WEB_PORT = int(E('WEB_PORT', '8090'))
logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
log = logging.getLogger('recorder')


def bloecke(vl):
    """Variablen nach Adresse sortiert in Lesebloecke <= 4096 Byte gruppieren."""
    lst = sorted(((n, a) for n, (t, a, e) in vl.entries.items() if a), key=lambda x: x[1])
    out, i = [], 0
    while i < len(lst):
        lo, j = lst[i][1], i
        while j + 1 < len(lst) and lst[j + 1][1] + 12 - lo <= 0x1000:
            j += 1
        out.append((lo, lst[j][1] + 12 - lo, lst[i:j + 1]))
        i = j + 1
    return out


def lesen(c, bl):
    w = {}
    for lo, ln, vars_ in bl:
        try:
            blk = c.get_data(lo, ln)
        except RuntimeError:
            continue                      # einzelner Block nicht lesbar -> auslassen
        for n, a in vars_:
            w[n] = struct.unpack_from('<i', blk, a - lo + 4)[0]
    return w


class Datei:
    def __init__(self):
        self.tag, self.f = None, None

    def schreiben(self, obj):
        tag = time.strftime('%Y-%m-%d')
        neu = tag != self.tag
        if neu:
            if self.f:
                self.f.close()
            os.makedirs(OUT_DIR, exist_ok=True)
            self.f = open(os.path.join(OUT_DIR, 'kessel_%s.jsonl' % tag), 'a', encoding='utf-8')
            self.tag = tag
        obj = dict(t=time.strftime('%Y-%m-%dT%H:%M:%S'), **obj)
        self.f.write(json.dumps(obj, ensure_ascii=False, separators=(',', ':')) + '\n')
        self.f.flush()
        return neu


def vorladen(st):
    """Heutige Aufzeichnung einlesen, damit Verlauf/Aenderungszeiten einen Neustart ueberleben."""
    from datetime import datetime
    pfad = os.path.join(OUT_DIR, 'kessel_%s.jsonl' % time.strftime('%Y-%m-%d'))
    if not os.path.exists(pfad):
        return
    n = 0
    with open(pfad, encoding='utf-8') as f:
        for zeile in f:
            try:
                o = json.loads(zeile)
                ts = datetime.strptime(o['t'], '%Y-%m-%dT%H:%M:%S').timestamp()
                if o['art'] == 'meta':
                    st.setze_meta(o['vars'])
                elif o['art'] in ('voll', 'delta'):
                    st.neue_werte(o['werte'], ts, live=False)
                    n += 1
            except Exception:
                continue
    log.info('vorgeladen: %d Eintraege aus %s', n, pfad)


def main():
    log.info('Recorder: Kessel %s:%d, alle %ss, Ziel %s', HOST, PORT, INTERVAL, OUT_DIR)
    d = Datei()
    st = W.Stand(INTERVAL)
    if WEB_PORT:
        try:
            vorladen(st)
        except Exception as e:
            log.warning('vorladen: %s', e)
        W.starten(st, WEB_PORT)
        log.info('Webseite auf Port %d', WEB_PORT)
    while True:
        try:
            with L.LslOnline(HOST, PORT, 10.0) as c:
                c.login()
                vl = L.VarList(c)
                bl = bloecke(vl)
                meta = {n: ({'typ': '%02x' % t, 'enum': e} if e else {'typ': '%02x' % t})
                        for n, (t, a, e) in vl.entries.items() if a}
                st.setze_meta(meta)
                log.info('verbunden: %d Variablen in %d Bloecken', len(meta), len(bl))
                alt = None
                while True:
                    t0 = time.time()
                    w = lesen(c, bl)
                    if alt is None or time.strftime('%Y-%m-%d') != d.tag:
                        d.schreiben({'art': 'meta', 'vars': meta})
                        d.schreiben({'art': 'voll', 'werte': w})
                    else:
                        delta = {k: v for k, v in w.items() if alt.get(k) != v}
                        if delta:
                            d.schreiben({'art': 'delta', 'werte': delta})
                    alt = w
                    st.neue_werte(w)
                    time.sleep(max(1.0, INTERVAL - (time.time() - t0)))
        except Exception as e:
            log.warning('Verbindung: %s - neuer Versuch', e)
            st.getrennt(str(e))
            try:
                d.schreiben({'art': 'fehler', 'text': str(e)})
            except Exception:
                pass
            time.sleep(max(INTERVAL, 15))


if __name__ == '__main__':
    main()
