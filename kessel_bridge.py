#!/usr/bin/env python3
"""
kessel_bridge.py - Attack SLX Holzkessel -> MQTT (Home-Assistant-Discovery) + HTTP fuer Loxone.

STRIKT READ-ONLY: nutzt lslonline.py, das nur Login, GETPROTOCOLVERSION, GETVARADR und GETDATA senden kann.
Konfiguration ueber Umgebungsvariablen (siehe README.md).
"""
import os, json, time, threading, logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import lslonline as L

E = os.environ.get


def pflicht(name):
    v = os.environ.get(name)
    if not v:
        raise SystemExit("Umgebungsvariable %s fehlt (IP/Hostname des Kessels, z. B. KESSEL_HOST=192.0.2.10)" % name)
    return v


KESSEL_HOST = pflicht('KESSEL_HOST')
KESSEL_PORT = int(E('KESSEL_PORT', '1954'))
POLL = float(E('POLL_SEC', '30'))
HTTP_PORT = int(E('HTTP_PORT', '8080'))
MQTT_HOST = E('MQTT_HOST', '')
MQTT_PORT = int(E('MQTT_PORT', '1883'))
MQTT_USER, MQTT_PASS = E('MQTT_USER', ''), E('MQTT_PASS', '')
TOPIC = E('MQTT_TOPIC', 'attack_kessel')
DISC = E('HA_DISCOVERY_PREFIX', 'homeassistant')

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
log = logging.getLogger('kessel')

TEXT = {
    'WOOD_OFF': 'Aus', 'WOOD_HEATING': 'Heizen', 'WOOD_IGITION': 'Zuendung', 'WOOD_PREHEATING': 'Vorheizen',
    'WOOD_REGULATION': 'Regelung', 'WOOD_BURNOUT': 'Ausbrennen', 'WOOD_GLOW': 'Glut', 'WOOD_ERROR': 'Fehler',
    'WOOD_FILLING': 'Nachlegen',
    'BOILER_OFF': 'Aus', 'BOILER_MANUAL': 'Hand', 'BOILER_AUTOMATIC': 'Automatik', 'BOILER_TIME': 'Zeit',
    'BOILER_THERMOSTAT': 'Thermostat', 'BOILER_WOODBRICK': 'Holz',
    'B_STANDBY': 'Bereit', 'B_WAIT': 'Warten', 'B_STARTING': 'Start', 'B_REGULATION': 'Regelung',
    'B_STOPPING': 'Stopp', 'B_ERROR': 'Fehler', 'B_EXTERNALS': 'Extern',
}
TEMPS = [('kessel_temp', 'Kesseltemperatur'), ('abgas_temp', 'Abgastemperatur'), ('puffer_oben', 'Puffer oben'),
         ('puffer_mitte', 'Puffer Mitte'), ('ruecklauf_temp', 'Ruecklauftemperatur'),
         ('kessel_temp_soll', 'Kessel Solltemperatur'), ('abgas_temp_soll', 'Abgas Solltemperatur')]
PROZENT = [('rest_o2', 'Restsauerstoff'), ('o2_soll', 'Restsauerstoff Soll'), ('saugzug', 'Saugzug'),
           ('primaerluft', 'Primaerluftklappe'), ('sekundaerluft', 'Sekundaerluftklappe')]
# (Schluessel, Name, device_class, Ausdruck fuer ON)
BINAER = [('pumpe', 'Kesselpumpe', 'running', 'value_json.pumpe == 1'),
          ('fuelltuer', 'Fuelltuer', 'door', 'value_json.fuelltuer_zu == 0'),
          ('stb', 'STB ausgeloest', 'problem', 'value_json.stb_ok == 0'),
          ('sicherung_motor', 'Sicherung Motor', 'problem', 'value_json.sicherung_motor_ok == 0'),
          ('sicherung_magnet', 'Sicherung Magnet', 'problem', 'value_json.sicherung_magnet_ok == 0'),
          ('netzteil', 'Netzteil 24 V', 'problem', 'value_json.netzteil_ok == 0'),
          ('reinigung', 'Tauscherreinigung laeuft', 'running', 'value_json.reinigung_aktiv'),
          ('ausbrennen', 'Ausbrennen (nachlegen)', None, 'value_json.ausbrennen')]
TEXTS = [('holz_zustand', 'Holz Abbrandzustand'), ('kessel_modus', 'Kessel Betriebsart'),
         ('kessel_zustand', 'Kessel Zustand')]

state = {'online': False, 'werte': {}, 'zeit': 0.0, 'fehler': 'noch keine Verbindung'}
lock = threading.Lock()


def aufbereiten(w):
    out = dict(w)
    for k, _ in TEXTS:
        if isinstance(w.get(k), str):
            out[k] = TEXT.get(w[k], w[k])
    return out


def snapshot():
    with lock:
        s = dict(state)
    s['online'] = bool(s['online'] and time.time() - s['zeit'] < 3 * POLL + 30)
    return s


# ---------------------------------------------------------------- MQTT (optional)
mq = None


def mqtt_start():
    global mq
    if not MQTT_HOST:
        log.info('MQTT_HOST leer -> MQTT aus, nur HTTP')
        return
    import paho.mqtt.client as mqtt
    try:
        mq = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id='attack-kessel-bridge')
    except AttributeError:
        mq = mqtt.Client(client_id='attack-kessel-bridge')
    if MQTT_USER:
        mq.username_pw_set(MQTT_USER, MQTT_PASS)
    mq.will_set(TOPIC + '/status', 'offline', retain=True)
    mq.on_connect = lambda *a: (log.info('MQTT verbunden'), discovery(), mqtt_publish())
    mq.connect_async(MQTT_HOST, MQTT_PORT, keepalive=60)
    mq.loop_start()


def discovery():
    dev = {'identifiers': ['attack_slx_kessel'], 'name': 'Holzkessel Attack SLX',
           'manufacturer': 'Attack', 'model': 'SLX 30 Lambda Touch'}
    base = {'state_topic': TOPIC + '/state', 'availability_topic': TOPIC + '/status', 'device': dev}
    def pub(kind, key, cfg):
        c = dict(base, unique_id='attack_kessel_' + key, object_id='attack_kessel_' + key, **cfg)
        mq.publish('%s/%s/attack_kessel/%s/config' % (DISC, kind, key), json.dumps(c), retain=True)
    for key, name in TEMPS:
        pub('sensor', key, {'name': name, 'unit_of_measurement': '°C', 'device_class': 'temperature',
                            'state_class': 'measurement', 'value_template': '{{ value_json.%s }}' % key})
    for key, name in TEXTS:
        pub('sensor', key, {'name': name, 'value_template': '{{ value_json.%s }}' % key})
    for key, name in PROZENT:
        pub('sensor', key, {'name': name, 'unit_of_measurement': '%', 'state_class': 'measurement',
                            'value_template': '{{ value_json.%s }}' % key})
    for key, name, dc, ausdruck in BINAER:
        cfg = {'name': name, 'value_template': "{{ 'ON' if %s else 'OFF' }}" % ausdruck}
        if dc:
            cfg['device_class'] = dc
        pub('binary_sensor', key, cfg)
    for alt in ('rest_o2_roh', 'kessel_temp_anford'):          # alte Entitaeten entfernen
        mq.publish('%s/sensor/attack_kessel/%s/config' % (DISC, alt), '', retain=True)


def mqtt_publish():
    if mq is None:
        return
    s = snapshot()
    mq.publish(TOPIC + '/status', 'online' if s['online'] else 'offline', retain=True)
    if s['online']:
        mq.publish(TOPIC + '/state', json.dumps(s['werte'], ensure_ascii=False), retain=True)


# ---------------------------------------------------------------- Kessel abfragen
def poll_loop():
    while True:
        try:
            with L.LslOnline(KESSEL_HOST, KESSEL_PORT, 10.0) as c:
                c.login()
                k = L.Kessel(c)
                if k.fehlend:
                    log.warning('Datenpunkte nicht gefunden: %s', k.fehlend)
                log.info('Kessel verbunden, %d Datenpunkte aufgeloest', len(k.punkte))
                while True:
                    w = aufbereiten(k.lesen())
                    with lock:
                        state.update(online=True, werte=w, zeit=time.time(), fehler=None)
                    mqtt_publish()
                    time.sleep(POLL)
        except Exception as e:
            with lock:
                state.update(online=False, fehler=str(e))
            mqtt_publish()
            log.warning('Kessel-Verbindung: %s - neuer Versuch', e)
            time.sleep(max(POLL, 15))


# ---------------------------------------------------------------- HTTP (Loxone + Diagnose)
def loxone_text(s):
    w = s['werte'] if s['online'] else {}
    zeilen = ['online=%d' % (1 if s['online'] else 0)]
    for k, v in w.items():
        if isinstance(v, bool):
            zeilen.append('%s=%d' % (k, v))
        elif isinstance(v, (int, float)) and v is not None:
            zeilen.append('%s=%s' % (k, v))
    return '\n'.join(zeilen) + '\n'


class H(BaseHTTPRequestHandler):
    def do_GET(self):
        s = snapshot()
        if self.path.startswith('/loxone'):
            body, ctype = loxone_text(s), 'text/plain; charset=utf-8'
        elif self.path.startswith('/json') or self.path == '/':
            body, ctype = json.dumps(s, ensure_ascii=False, indent=1), 'application/json; charset=utf-8'
        else:
            self.send_error(404); return
        b = body.encode('utf-8')
        self.send_response(200)
        self.send_header('Content-Type', ctype); self.send_header('Content-Length', str(len(b)))
        self.end_headers(); self.wfile.write(b)

    def log_message(self, *a):
        pass


if __name__ == '__main__':
    log.info('Start: Kessel %s:%d, alle %ss, HTTP :%d, MQTT %s', KESSEL_HOST, KESSEL_PORT, POLL, HTTP_PORT,
             MQTT_HOST or 'aus')
    mqtt_start()
    threading.Thread(target=poll_loop, daemon=True).start()
    ThreadingHTTPServer(('0.0.0.0', HTTP_PORT), H).serve_forever()
