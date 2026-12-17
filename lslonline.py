#!/usr/bin/env python3
"""
lslonline.py - READ-ONLY Client fuer das LASAL-Online-Protokoll (TCP 1954), Salamander/LRT 09.04.

Protokoll statisch rekonstruiert fuer Interoperabilitaet (Steuerungs-Software 09.04.080), siehe docs/protokoll.md.

SICHERHEIT: Das Werkzeug kann ausschliesslich diese Befehle senden (harte Whitelist):
    0x01 SIC_LOGIN          (fester Text "SIGMATEK GmbH & Co KG", ohne ";RUNUC")
    0x6d GETPROTOCOLVERSION
    0x65 GETVARADR          (Name -> Adresse)
    0x42 GETDATA            (Speicher lesen, max. 4096 Byte)
Schreibende/steuernde Befehle (SETDATA, RESET, RUN, LOAD..., SENDCMDSTR ...) sind nicht implementiert.

Rahmen (Request und Reply gleich aufgebaut):
    Header 12 Byte, little endian:
        u16 magic   = 0x0001
        u16 seq     (Reply spiegelt seq)
        u16 blklen  Request: Laenge Befehlsblock (=1, nur Befehlsbyte); Reply: Laenge Statusblock (=3)
        u32 datalen Laenge der folgenden Nutzdaten
        u16 chk     = ~(Summe der 5 vorigen u16) & 0xffff   (Summe aller 6 u16 == 0xffff)
    dann blklen Byte Block, dann datalen Byte Daten.
    Reply-Statusblock: [0]=Befehlsstatus (0=ok, sonst Fehler), [1]=Appl-Status, [2]=Flags.

Aufrufe:
    python lslonline.py selftest
    python lslonline.py <ip> version
    python lslonline.py <ip> addr <Name> [<Name> ...]
    python lslonline.py <ip> read <adresse|Name>[+off] <laenge>
    python lslonline.py <ip> server <Objekt> <offset>        (liest 12 Byte Server-Slot, zeigt Deutungen)
    python lslonline.py <ip> catalog                          (alle bekannten Datenpunkte einmal lesen)
    python lslonline.py <ip> werte [--loop 30]                (Kesselwerte als JSON, Aufloesung ueber _VARLIST)
Optionen: --port 1954  --timeout 5
"""
import socket, struct, sys, argparse, threading, time

PORT = 1954
LOGIN_TEXT = b"SIGMATEK GmbH & Co KG"

CMD_LOGIN = 0x01
CMD_GETPROTOCOLVERSION = 0x6D
CMD_GETVARADR = 0x65
CMD_GETDATA = 0x42
ALLOWED = {CMD_LOGIN, CMD_GETPROTOCOLVERSION, CMD_GETVARADR, CMD_GETDATA}

# Fuehlerzuordnung laut Verdrahtungstabelle M00359/M00362 (09.04) - am Geraet pruefen
TF_NAMES = {1: "Kesseltemperatur", 2: "Abgastemperatur", 3: "Puffer oben", 4: "Puffer unten", 9: "Ruecklauf"}

# Bekannte Datenpunkte (Objekt, Server-Offset, Beschreibung) - aus Klassentabellen 09.04, am Geraet verifizieren
CATALOG = [
    ("WoodBrickBurner1", 0x018, "WoodBoilerMode (Abbrandzustand, BURNOUT=Ausbrennen?)"),
    ("BoilerManager1", 0x024, "ActBoilerState"),
    ("BoilerManager1", 0x018, "ActBoilerMode"),
    ("BoilerManager1", 0x078, "BoilerTempActual (Kesseltemp)"),
    ("BoilerManager1", 0x084, "BoilerTempSetValue (Kessel-Soll)"),
    ("BoilerManager1", 0x03c, "BackTempActual (Ruecklauf)"),
    ("BoilerManager1", 0x0b4, "ExhaustTempActual (Abgas)"),
    ("BoilerManager1", 0x0cc, "FuelDoorVisu (Fuelltuer)"),
    ("BoilerManager1", 0x090, "BoilerWorkingHours"),
    ("BoilerManager1", 0x09c, "BoilerWorkingHoursWood"),
    ("BoilerManager1", 0x234, "KWh"),
    ("LambdaController1", 0x024, "sRestO2 (Lambda/Rest-O2)"),
    ("LambdaController1", 0x018, "sHWValue (Lambda roh)"),
] + [("TempFilter%d" % i, 0x00c, "sFilterOut " + TF_NAMES.get(i, "(Fuehler %d)" % i)) for i in range(1, 10)]

WOOD_MODES = ["WOOD_OFF", "WOOD_HEATING", "WOOD_IGITION", "WOOD_PREHEATING", "WOOD_REGULATION",
              "WOOD_BURNOUT", "WOOD_GLOW", "WOOD_ERROR", "WOOD_FILLING"]  # Reihenfolge aus Visu, Werte vermutet


def checksum(words5):
    return (~sum(words5)) & 0xFFFF


def build_frame(seq, block, data):
    w = [0x0001, seq & 0xFFFF, len(block), len(data) & 0xFFFF, (len(data) >> 16) & 0xFFFF]
    hdr = struct.pack('<HHHIH', w[0], w[1], w[2], len(data), checksum(w))
    return hdr + block + data


def parse_header(h):
    magic, seq, blklen, datalen, chk = struct.unpack('<HHHIH', h)
    words = struct.unpack('<6H', h)
    if (magic & 0xFF) != 1:
        raise ValueError("Header: magic %#06x ungueltig" % magic)
    if (sum(words) & 0xFFFF) != 0xFFFF:
        raise ValueError("Header: Pruefsumme falsch")
    return seq, blklen, datalen


def recv_exact(sock, n):
    buf = b''
    while len(buf) < n:
        c = sock.recv(n - len(buf))
        if not c:
            raise ConnectionError("Verbindung vom Geraet geschlossen")
        buf += c
    return buf


class LslOnline:
    def __init__(self, host, port=PORT, timeout=5.0, verbose=False):
        self.host, self.port, self.timeout, self.verbose = host, port, timeout, verbose
        self.sock = None
        self.seq = 1

    def __enter__(self):
        self.sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        self.sock.settimeout(self.timeout)
        return self

    def __exit__(self, *a):
        try:
            self.sock.close()
        except Exception:
            pass

    def request(self, cmd, data=b''):
        if cmd not in ALLOWED:
            raise PermissionError("Befehl %#04x ist nicht freigegeben (read-only Whitelist)" % cmd)
        seq = self.seq
        self.seq = (self.seq + 1) & 0xFFFF or 1
        frame = build_frame(seq, bytes([cmd]), data)
        if self.verbose:
            print(">>", frame.hex(' '))
        self.sock.sendall(frame)
        for _ in range(20):  # fremde/alte Antworten mit anderer seq ueberspringen
            h = recv_exact(self.sock, 12)
            rseq, blklen, datalen = parse_header(h)
            if blklen > 0x7D3 or datalen > 0x100000:
                raise ValueError("Antwort unplausibel gross (blk=%d data=%d)" % (blklen, datalen))
            blk = recv_exact(self.sock, blklen)
            payload = recv_exact(self.sock, datalen)
            if self.verbose:
                print("<<", (h + blk + payload).hex(' '))
            if rseq == seq:
                status = blk[0] if blk else 0xFF
                return status, blk, payload
        raise TimeoutError("keine passende Antwort (seq %d)" % seq)

    # --- Befehle ---
    def login(self):
        st, blk, data = self.request(CMD_LOGIN, LOGIN_TEXT)
        if st != 0:
            raise RuntimeError("Login abgelehnt, Status %d (Block %s)" % (st, blk.hex(' ')))
        return blk, data

    def protocol_version(self):
        st, blk, data = self.request(CMD_GETPROTOCOLVERSION)
        if st != 0:
            raise RuntimeError("GETPROTOCOLVERSION Status %d" % st)
        return struct.unpack('<%dI' % (len(data) // 4), data[:len(data) // 4 * 4])

    def var_addr(self, name):
        st, blk, data = self.request(CMD_GETVARADR, name.encode('ascii') + b'\0')
        if st != 0 or len(data) < 4:
            return None
        return struct.unpack('<I', data[:4])[0]

    def get_data(self, addr, length):
        if not (0 < length <= 0x1000):
            raise ValueError("Laenge 1..4096")
        st, blk, data = self.request(CMD_GETDATA, struct.pack('<IH', addr, length))
        if st != 0:
            raise RuntimeError("GETDATA %#x/%d abgelehnt, Status %d" % (addr, length, st))
        if len(data) != length:
            raise RuntimeError("GETDATA lieferte %d statt %d Byte" % (len(data), length))
        return data


def hexdump(addr, data):
    for i in range(0, len(data), 16):
        c = data[i:i + 16]
        print("  %08x  %-48s %s" % (addr + i, c.hex(' '), ''.join(chr(x) if 32 <= x < 127 else '.' for x in c)))


def interpret_slot(raw):
    """12-Byte-Server-Slot: zeigt dwords, und Wert-Kandidaten bei +0/+4/+8."""
    dw = struct.unpack('<3I', raw)
    out = []
    for i, v in enumerate(dw):
        si = struct.unpack('<i', struct.pack('<I', v))[0]
        f = struct.unpack('<f', struct.pack('<I', v))[0]
        fs = ('%.3f' % f) if (abs(f) < 1e7 and (abs(f) > 1e-4 or v == 0)) else '-'
        out.append("+%d: 0x%08x  int=%d  /10=%.1f  float=%s" % (i * 4, v, si, si / 10.0, fs))
    return out


def resolve(c, spec):
    off = 0
    if '+' in spec:
        spec, o = spec.split('+', 1)
        off = int(o, 0)
    try:
        return int(spec, 0) + off
    except ValueError:
        a = c.var_addr(spec)
        if a is None:
            raise SystemExit("Name '%s' nicht gefunden (GETVARADR)" % spec)
        return a + off


def run(args):
    with LslOnline(args.host, args.port, args.timeout, args.verbose) as c:
        blk, txt = c.login()
        print("Login ok  (Status %s, Antworttext %r)" % (blk.hex(' '), txt.decode('latin1')))
        if args.cmd == 'version':
            print("Protokollversion:", ', '.join('%#x' % v for v in c.protocol_version()))
        elif args.cmd == 'addr':
            for n in args.rest:
                a = c.var_addr(n)
                print("%-30s %s" % (n, ('0x%08x' % a) if a is not None else 'nicht gefunden'))
        elif args.cmd == 'read':
            addr = resolve(c, args.rest[0]); ln = int(args.rest[1], 0)
            hexdump(addr, c.get_data(addr, ln))
        elif args.cmd == 'server':
            base = resolve(c, args.rest[0]); off = int(args.rest[1], 0)
            raw = c.get_data(base + off, 12)
            print("%s + %#x  (Adresse 0x%08x)" % (args.rest[0], off, base + off))
            for l in interpret_slot(raw):
                print("   ", l)
        elif args.cmd == 'catalog':
            bases = {}
            for obj, off, desc in CATALOG:
                if obj not in bases:
                    bases[obj] = c.var_addr(obj)
                b = bases[obj]
                if b is None:
                    print("%-18s +%#05x  %-45s  Objekt nicht gefunden" % (obj, off, desc)); continue
                try:
                    raw = c.get_data(b + off, 12)
                except Exception as e:
                    print("%-18s +%#05x  %-45s  Fehler: %s" % (obj, off, desc, e)); continue
                dw = struct.unpack('<3i', raw)
                extra = ''
                if obj == 'WoodBrickBurner1' and 0 <= dw[1] < len(WOOD_MODES):
                    extra = '  (+4 -> %s?)' % WOOD_MODES[dw[1]]
                print("%-18s +%#05x  %-45s  @%08x  %s%s" % (obj, off, desc, b + off, raw.hex(' '), extra))
                time.sleep(0.02)


# ---------------------------------------------------------------- Namensaufloesung ueber das Visu-Verzeichnis _VARLIST
# GETVARADR kennt nur globale .lob-Exporte, keine Objekte. Die Visu (M00397) haelt aber ein Verzeichnis aller
# angezeigten Variablen: _VARLIST (gepackt) +0 Anzahl, +0x10 Datensaetze (je 0x46 Byte), +0x14 Namenspool,
# +0x1c Poolgroesse, +0x2c Namensliste (je u32 ptr, u32 len). Datensatz i gehoert zu Name i.
# Datensatz: Byte 0 Typ (0x0b Objekt, 0x00/0x02 Server, 0x0e Enum-Server, 0x0f Enum-Text in Wertreihenfolge),
# +0x35 u32 Adresse des 12-Byte-Server-Slots (bei Objekten die Objektbasis). Wert = int32 bei Slot+4.
# Heap-Adressen koennen je Boot wechseln -> bei jeder Verbindung neu aufloesen.
REC_SIZE = 0x46


def read_block(c, addr, length):
    buf = b''
    while len(buf) < length:
        buf += c.get_data(addr + len(buf), min(0x1000, length - len(buf)))
    return buf


class VarList:
    def __init__(self, c):
        base = c.var_addr('_VARLIST')
        if base is None:
            raise RuntimeError("_VARLIST nicht gefunden (Visu nicht geladen?)")
        h = c.get_data(base, 0x30)
        n, recs, pool, poolsz, names = (struct.unpack_from('<I', h, o)[0] for o in (0, 0x10, 0x14, 0x1c, 0x2c))
        if not (0 < n < 100000 and 0 < poolsz < 0x400000):
            raise RuntimeError("_VARLIST-Kopf unplausibel")
        nm = read_block(c, names, n * 8)
        pl = read_block(c, pool, poolsz)
        rc = read_block(c, recs, n * REC_SIZE)
        self.entries = {}          # 'OBJ.SERVER' (gross) -> (typ, slotadresse, [enumtexte])
        obj = ''
        cur = None
        for i in range(n):
            a, l = struct.unpack_from('<II', nm, i * 8)
            name = pl[a - pool:a - pool + l].decode('latin1') if pool <= a < pool + poolsz else ''
            typ = rc[i * REC_SIZE]
            adr = struct.unpack_from('<I', rc, i * REC_SIZE + 0x35)[0]
            if typ == 0x0b:
                obj, cur = name, None
                continue
            if typ == 0x0f:
                if cur is not None:
                    cur[2].append(name)
                continue
            cur = (typ, adr, [])
            self.entries[(obj + '.' + name).upper()] = cur

    def find(self, name):
        return self.entries.get(name.upper())


# Datenpunkte: (Schluessel, Objekt.Server, Teiler, Einheit). Teiler None = Enum/roh.
DATENPUNKTE = [
    ('holz_zustand',        'WoodBrickBurner1.WoodBoilerMode',          None, ''),
    ('kessel_modus',        'BoilerManager1.ActBoilerMode',             None, ''),
    ('kessel_zustand',      'BoilerManager1.ActBoilerState',            None, ''),
    ('kessel_temp',         'HZS52101.Temp1',                           10,   'degC'),
    ('abgas_temp',          'HZS52101.Temp2',                           10,   'degC'),
    ('puffer_oben',         'HZS52101.Temp3',                           10,   'degC'),
    ('puffer_mitte',        'HZS52101.Temp4',                           10,   'degC'),
    ('ruecklauf_temp',      'HZS52101.Temp5',                           10,   'degC'),
    ('kessel_temp_soll',    'BoilerManager1.BoilerTempSetValue',        10,   'degC'),   # = Display-Soll
    ('abgas_temp_soll',     'WoodBrickBurner1.ExhaustTempSetValueVisu', 10,   'degC'),
    ('rest_o2',             'LambdaController1.sRestO2',                1000, '%'),
    ('o2_soll',             'WoodBrickBurner1.O2SetValueVisu',          1000, '%'),
    ('saugzug',             'ExhaustFanController1.FanSpeedPercent',    10,   '%'),
    ('primaerluft',         'PriAirManager.FanSpeedPercent',            10,   '%'),
    ('sekundaerluft',       'SecAirManager.FanSpeedPercent',            10,   '%'),
    ('pumpe',               'HZS52101.DO7',                             None, '1=an'),
    ('fuelltuer_zu',        'HZS52101.DI1',                             None, '1=zu 0=offen'),
    ('stb_ok',              'HZS52101.DI_STB',                          None, '1=ok 0=STB ausgeloest'),
    ('sicherung_motor_ok',  'HZS52101.Motor_Fuse',                      None, '1=ok'),
    ('sicherung_magnet_ok', 'HZS52101.Magnetic_Fuse',                   None, '1=ok'),
    ('netzteil_ok',         'HZS52101.DI9_DCOK',                        None, '1=ok'),
    ('reinigung_modus',     'ExchangerCleaning1.WorkingMode',           None, '7=reinigt'),
]


class Kessel:
    """Loest die Datenpunkte einmal pro Verbindung auf und liest sie danach nur noch per GETDATA."""
    def __init__(self, c):
        vl = VarList(c)
        self.c, self.punkte, self.fehlend = c, [], []
        for key, name, div, unit in DATENPUNKTE:
            e = vl.find(name)
            if e is None or e[1] == 0:
                self.fehlend.append(name)
            else:
                self.punkte.append((key, name, div, unit, e[1], e[2]))

    def lesen(self):
        out = {'zeit': time.strftime('%Y-%m-%dT%H:%M:%S')}
        for key, name, div, unit, adr, enum in self.punkte:
            v = struct.unpack_from('<i', self.c.get_data(adr, 12), 4)[0]
            if enum:
                out[key] = enum[v] if 0 <= v < len(enum) else v
                out[key + '_nr'] = v
            elif div:
                out[key] = None if v <= -3000 else round(v / div, 1)
            else:
                out[key] = v
        out['ausbrennen'] = out.get('holz_zustand') == 'WOOD_BURNOUT'
        out['reinigung_aktiv'] = out.get('reinigung_modus_nr', out.get('reinigung_modus')) == 7
        # Kennzahlen (grobe Schaetzung aus 2 Kessel-Fuehlern; Vorgaben Nutzer 2026-12-13,
        # Referenz 28 C, voll 75 C, Abgas-Soll-Band 140..150). Genau spaeter ueber 5 Loxone-Fuehler.
        V_REF, V_FULL, LITER, C_W, A_MIN, A_MAX = 28.0, 75.0, 3000, 1.163, 140.0, 150.0
        asoll, hz = out.get('abgas_temp_soll'), out.get('holz_zustand_nr')
        if asoll is not None:
            p = max(0.0, min(100.0, (asoll - A_MIN) / (A_MAX - A_MIN) * 100))
            out['leistung_prozent'] = round(p) if (isinstance(hz, int) and hz in (1, 2, 3, 4, 5)) else 0
        oben, unten = out.get('puffer_oben'), out.get('puffer_mitte')
        if oben is not None and unten is not None:
            sp = V_FULL - V_REF
            lad = (max(0.0, min(1.0, (oben - V_REF) / sp)) + max(0.0, min(1.0, (unten - V_REF) / sp))) / 2
            out['puffer_ladung_prozent'] = round(lad * 100)
            out['puffer_energie_kwh'] = round(lad * LITER * C_W * sp / 1000)
        return out


def werte(args):
    import json
    while True:
        try:
            with LslOnline(args.host, args.port, args.timeout, args.verbose) as c:
                c.login()
                k = Kessel(c)
                if k.fehlend:
                    print(json.dumps({'warnung': 'nicht gefunden', 'namen': k.fehlend}), file=sys.stderr)
                while True:
                    print(json.dumps(k.lesen(), ensure_ascii=False), flush=True)
                    if not args.loop:
                        return
                    time.sleep(args.loop)
        except (OSError, RuntimeError, ValueError, TimeoutError) as e:
            if not args.loop:
                raise
            print(json.dumps({'fehler': str(e)}), file=sys.stderr, flush=True)
            time.sleep(max(args.loop, 10))


# ---------------------------------------------------------------- Selbsttest gegen lokalen Server-Nachbau
class MockPlc(threading.Thread):
    """Nachbau des Server-Verhaltens (CommReadHeader/Command/login/protocol/getData/cmdGetVarAddr) fuer Offline-Test."""
    def __init__(self):
        super().__init__(daemon=True)
        self.srv = socket.socket(); self.srv.bind(('127.0.0.1', 0)); self.srv.listen(1)
        self.port = self.srv.getsockname()[1]
        self.mem = {0x72001000 + i: (i * 7) & 0xFF for i in range(0x300)}
        self.mem.update({0x72001018 + 4 + i: b for i, b in enumerate(struct.pack('<i', 5))})
        self.symbols = {'WOODBRICKBURNER1': 0x72001000}
        self.received = []

    def reply(self, s, seq, status, data=b''):
        blk = bytes([status, 0x1a, 0])
        s.sendall(build_frame(seq, blk, data)[:0] + struct.pack('<HHHIH', 1, seq, 3, len(data),
                  checksum([1, seq, 3, len(data) & 0xFFFF, len(data) >> 16])) + blk + data)

    def run(self):
        s, _ = self.srv.accept()
        logged = False
        try:
            while True:
                h = recv_exact(s, 12)
                seq, blklen, datalen = parse_header(h)       # wirft bei falscher Pruefsumme
                assert 1 <= blklen <= 8
                blk = recv_exact(s, blklen); data = recv_exact(s, datalen)
                cmd = blk[0]; self.received.append(cmd)
                if not logged and cmd not in (0x01, 0x16):
                    self.reply(s, seq, 2); continue
                if cmd == 0x01:
                    if data[:21] != LOGIN_TEXT:
                        self.reply(s, seq, 2, data); continue
                    logged = True; self.reply(s, seq, 0, LOGIN_TEXT)
                elif cmd == 0x6D:
                    self.reply(s, seq, 0, struct.pack('<3I', 0x10C, 0x4B0, 0x4B0))
                elif cmd == 0x65:
                    a = self.symbols.get(data.rstrip(b'\0').decode().upper(), 0)
                    self.reply(s, seq, 0 if a else 2, struct.pack('<I', a) if a else b'')
                elif cmd == 0x42:
                    assert datalen == 6
                    addr, ln = struct.unpack('<IH', data)
                    if addr == 0 or ln > 0x1000 or any(addr + i not in self.mem for i in range(ln)):
                        self.reply(s, seq, 2); continue
                    self.reply(s, seq, 0, bytes(self.mem[addr + i] for i in range(ln)))
                else:
                    self.reply(s, seq, 2)
        except ConnectionError:
            pass


def selftest():
    # 1) Pruefsumme/Rahmen gegen die im Code beobachtete Rechnung
    f = build_frame(7, b'\x42', struct.pack('<IH', 0x12345678, 12))
    assert sum(struct.unpack('<6H', f[:12])) & 0xFFFF == 0xFFFF
    assert f[0] == 1 and struct.unpack_from('<H', f, 2)[0] == 7 and struct.unpack_from('<H', f, 4)[0] == 1
    assert struct.unpack_from('<I', f, 6)[0] == 6 and f[12] == 0x42 and len(f) == 12 + 1 + 6
    # 2) Whitelist
    c = LslOnline('x')
    for bad in (0x03, 0x04, 0x06, 0x36, 0x37):
        try:
            c.request(bad); raise AssertionError("Whitelist versagt")
        except PermissionError:
            pass
    # 3) Ende-zu-Ende gegen Nachbau
    m = MockPlc(); m.start()
    with LslOnline('127.0.0.1', m.port, 3) as c:
        c.login()
        assert c.protocol_version() == (0x10C, 0x4B0, 0x4B0)
        a = c.var_addr('WoodBrickBurner1'); assert a == 0x72001000
        assert c.var_addr('GibtsNicht') is None
        raw = c.get_data(a + 0x18, 12)
        assert struct.unpack_from('<i', raw, 4)[0] == 5
        try:
            c.get_data(0x10, 4); raise AssertionError("ungueltige Adresse nicht erkannt")
        except RuntimeError:
            pass
    assert set(m.received) <= ALLOWED, m.received
    print("Selbsttest OK: Rahmen/Pruefsumme, Whitelist, Login, Version, GETVARADR, GETDATA, Fehlerfall")


def main():
    if len(sys.argv) >= 2 and sys.argv[1] == 'selftest':
        selftest(); return
    ap = argparse.ArgumentParser(description="READ-ONLY LASAL-Online-Client (TCP 1954)")
    ap.add_argument('host'); ap.add_argument('cmd', choices=['version', 'addr', 'read', 'server', 'catalog', 'werte'])
    ap.add_argument('rest', nargs='*')
    ap.add_argument('--port', type=int, default=PORT); ap.add_argument('--timeout', type=float, default=5.0)
    ap.add_argument('-v', '--verbose', action='store_true')
    ap.add_argument('--loop', type=float, default=0, help='werte: alle N Sekunden erneut lesen')
    a = ap.parse_args()
    if a.cmd == 'werte':
        werte(a); return
    run(a)


if __name__ == '__main__':
    main()
