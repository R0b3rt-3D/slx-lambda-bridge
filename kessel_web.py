#!/usr/bin/env python3
"""
kessel_web.py - Mikro-Webseite fuer den Rekorder (nur Anzeige, schreibt nie zum Kessel).

  /             Live-Seite (Kopfwerte, Verlaufsdiagramme, interessante Variablen, alle Variablen mit Filter)
  /api/stand    Kopfwerte + interessante Variablen + Verbindungsstatus
  /api/verlauf  Verlauf der Diagrammwerte (seit Tagesbeginn bzw. Start)
  /api/alle     alle Variablen: Wert, Enum-Text, Zeitpunkt der letzten Aenderung, vorheriger Wert
"""
import json, time, threading, collections
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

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
    ('HZS52101.TEMP4', 'Puffer Mitte', 10, '°C'),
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
        ('HZS52101.TEMP3', 'Puffer oben', 10), ('HZS52101.TEMP4', 'Puffer Mitte', 10),
        ('HZS52101.TEMP5', 'Rücklauf', 10)]),
    ('o2', 'Rest-O2', '%', [('LAMBDACONTROLLER1.SRESTO2', 'Ist', 1000), ('WOODBRICKBURNER1.O2SETVALUEVISU', 'Soll', 1000)]),
    ('luft', 'Luftklappen', '%', [('PRIAIRMANAGER.FANSPEEDPERCENT', 'Primär', 10), ('SECAIRMANAGER.FANSPEEDPERCENT', 'Sekundär', 10)]),
    ('saugzug', 'Saugzug', '%', [('EXHAUSTFANCONTROLLER1.FANSPEEDPERCENT', 'Saugzug', 10)]),
]
DIAGRAMM_NAMEN = sorted({n for _, _, _, s in DIAGRAMME for n, _, _ in s})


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
            f = {'/api/stand': self.stand.stand, '/api/verlauf': self.stand.verlauf_json,
                 '/api/alle': self.stand.alle}.get(p)
            if f:
                return self._send(200, json.dumps(f(), ensure_ascii=False, separators=(',', ':')),
                                  'application/json; charset=utf-8')
            self._send(404, 'nicht gefunden', 'text/plain; charset=utf-8')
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
  <label class="sub">Zeitraum <select id="span"><option value="3600">1 h</option><option value="10800" selected>3 h</option>
  <option value="21600">6 h</option><option value="43200">12 h</option><option value="0">alles</option></select></label></div>
  <div class="chart" id="c-temp"></div></div>
 <div class="klein"><div class="chart" id="c-o2"></div><div class="chart" id="c-saugzug"></div><div class="chart" id="c-luft"></div></div>
</div>

<div class="card"><h2>Weitere Variablen (Rohwerte)</h2>
 <div class="scroll" style="max-height:none"><table><thead><tr><th>Variable</th><th class="num">Wert</th><th>Text</th><th class="num">vorher</th><th>geändert</th></tr></thead>
 <tbody id="inter"></tbody></table></div></div>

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
 const nT=gross?6:3;for(let i=0;i<=nT;i++){const x=t0+(t1-t0)*i/nT;g+=`<text x="${X(x)}" y="${H-6}" text-anchor="${i==0?'start':i==nT?'end':'middle'}" font-size="11" fill="var(--text-secondary)">${new Date(x*1000).toLocaleTimeString('de-DE',t1-t0<900?{}:{hour:'2-digit',minute:'2-digit'})}</text>`}
 let p='';dg.serien.forEach((s,i)=>{let d='',pen=false;s.werte.forEach((v,j)=>{if(v==null){pen=false;return}d+=(pen?'L':'M')+X(t[j]).toFixed(1)+','+Y(v).toFixed(1);pen=true});
  p+=`<path d="${d}" fill="none" stroke="${COL[i]}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>`});
 el.innerHTML=html+`<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(dg.titel)}">${g}${p}<line class="xh" y1="${m.t}" y2="${m.t+ih}" stroke="var(--text-secondary)" stroke-dasharray="3 3" visibility="hidden"/><g class="mk"></g><rect x="${m.l}" y="${m.t}" width="${iw}" height="${ih}" fill="transparent"/></svg><div class="tip"></div>`;
 const svg=el.querySelector('svg'),tip=el.querySelector('.tip'),xh=svg.querySelector('.xh'),mk=svg.querySelector('.mk');
 svg.onpointermove=e=>{const r=svg.getBoundingClientRect(),sx=(e.clientX-r.left)/r.width*W;if(sx<m.l||sx>W-m.r){svg.onpointerleave();return}
  const tt=t0+(sx-m.l)/iw*(t1-t0);let j=0,b=1e18;t.forEach((v,k)=>{const dd=Math.abs(v-tt);if(dd<b){b=dd;j=k}});
  const x=X(t[j]);xh.setAttribute('x1',x);xh.setAttribute('x2',x);xh.setAttribute('visibility','visible');
  mk.innerHTML=dg.serien.map((s,i)=>s.werte[j]==null?'':`<circle cx="${x}" cy="${Y(s.werte[j])}" r="4" fill="${COL[i]}" stroke="var(--surface-1)" stroke-width="2"/>`).join('');
  tip.innerHTML=`<b>${fmtT(t[j])}</b><br>`+dg.serien.map((s,i)=>`<i style="background:${COL[i]}"></i>${esc(s.label)}: ${fmtN(s.werte[j])}${dg.einheit?' '+dg.einheit:''}`).join('<br>');
  tip.style.display='block';const px=(x/W)*r.width,left=px+12+tip.offsetWidth>r.width?px-tip.offsetWidth-12:px+12;tip.style.left=left+'px';tip.style.top='30px'};
 svg.onpointerleave=()=>{xh.setAttribute('visibility','hidden');mk.innerHTML='';tip.style.display='none'};
}
function nice(x){const p=Math.pow(10,Math.floor(Math.log10(x))),f=x/p;return (f<=1?1:f<=2?2:f<=5?5:10)*p}

async function verlauf(){
 const d=await (await fetch('api/verlauf')).json();const span=+$('span').value;
 let i0=0;if(span&&d.t.length){const g=d.t[d.t.length-1]-span;while(i0<d.t.length&&d.t[i0]<g)i0++}
 const t=d.t.slice(i0);
 d.diagramme.forEach(dg=>{dg.serien.forEach(s=>s.werte=s.werte.slice(i0));chart($('c-'+dg.id),dg,t,dg.id==='temp')});
}
async function zyklus(){try{await stand();await alle();if(datenZeit!==gezeichnet){gezeichnet=datenZeit;await verlauf()}}catch(e){$('st').textContent='Seite: '+e;$('dot').style.background='var(--bad)'}}
$('filter').oninput=alle;$('nur').onchange=alle;$('span').onchange=verlauf;
zyklus();setInterval(zyklus,5000);
</script></body></html>
'''
