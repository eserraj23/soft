#!/usr/bin/env python3
"""NETCHAT: servidor HTTP + WebSocket solo con la biblioteca estándar."""
import base64, hashlib, json, os, queue, re, secrets, socket, struct, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

ROOT = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(ROOT, 'data.json')
PORT = int(os.environ.get('PORT', 3000))
FILE_MAX, MSG_MAX = 2 * 1024 * 1024, 3 * 1024 * 1024
LOCK = threading.RLock()
clients = set()
dirty = False
rooms = {}
if os.path.exists(DB):
    with open(DB, encoding='utf-8') as f:
        rooms = json.load(f)

class Fail(Exception): pass

def now(): return int(time.time() * 1000)
def rid(n): return ''.join(secrets.choice('ABCDEFGHJKLMNPQRSTUVWXYZ23456789') for _ in range(n))
def text_of(v, n): return ('' if v is None else str(v)).strip()[:n]
def pw_hash(p, salt): return hashlib.scrypt(p.encode(), salt=salt.encode(), n=16384, r=8, p=1, dklen=32).hex()
def num(v, default, low, high):
    try: v = int(float(v))
    except (TypeError, ValueError, OverflowError): v = 0
    return min(max(v or default, low), high)
def save():
    global dirty
    dirty = True

def saver():
    global dirty
    while True:
        time.sleep(1)
        with LOCK:
            if not dirty: continue
            data, dirty = json.dumps(rooms), False
        with open(DB + '.tmp', 'w', encoding='utf-8') as f: f.write(data)
        os.replace(DB + '.tmp', DB)

class Client:
    def __init__(self, sock):
        self.sock, self.u, self.room, self.hits = sock, None, None, []
        self.out = queue.Queue(maxsize=200)
        threading.Thread(target=self.writer, daemon=True).start()
    def put(self, opcode, data):
        try: self.out.put_nowait((opcode, data))
        except queue.Full: self.kill()
    def tx(self, obj): self.put(1, json.dumps(obj).encode())
    def kill(self):
        try: self.sock.shutdown(socket.SHUT_RDWR)
        except OSError: pass
    def writer(self):
        last = time.time()
        try:
            while True:
                if time.time() - last > 30:
                    self.send_frame(9, b''); last = time.time()
                try: opcode, data = self.out.get(timeout=5)
                except queue.Empty: continue
                if opcode is None: return
                self.send_frame(opcode, data)
        except OSError:
            self.kill()
    def send_frame(self, opcode, data):
        n = len(data)
        if n < 126: head = struct.pack('!BB', 128 | opcode, n)
        elif n < 65536: head = struct.pack('!BBH', 128 | opcode, 126, n)
        else: head = struct.pack('!BBQ', 128 | opcode, 127, n)
        self.sock.sendall(head + data)

def online(): return [c for c in list(clients) if c.u]
def in_room(i): return [c for c in online() if c.room == i]
def role(r, uid): return 'admin' if r['owner'] == uid else 'mod' if uid in r['mods'] else 'user'
def emit(i, obj):
    for c in in_room(i): c.tx(obj)
def note(i, text): emit(i, {'t': 'note', 'text': text})

def lists():
    for c in online():
        c.tx({'t': 'rooms', 'rooms': [
            {'id': r['id'], 'name': r['name'], 'pub': r['pub'], 'lock': bool(r['pass']),
             'n': len({x.u['id'] for x in in_room(r['id'])})}
            for r in rooms.values() if r['pub'] or c.u['id'] in r['members']]})

def users(i):
    r = rooms.get(i)
    if not r: return
    found = {c.u['id']: {**c.u, 'role': role(r, c.u['id'])} for c in in_room(i)}
    for c in in_room(i):
        c.tx({'t': 'users', 'users': list(found.values()),
              'bans': [] if role(r, c.u['id']) == 'user' else r['bans']})

def leave(w):
    i = w.room
    if not i: return
    w.room = None
    if not any(c.u['id'] == w.u['id'] for c in in_room(i)): note(i, w.u['name'] + ' ha salido')
    users(i)

def join(w, d):
    code = text_of(d.get('code'), 12).upper()
    if code: r = next((x for x in rooms.values() if x['code']['c'] == code), None)
    else: r = rooms.get(str(d.get('id')))
    if not r: raise Fail('Sala o código no válido')
    me = w.u['id']
    member = me in r['members']
    if any(b['id'] == me for b in r['bans']): raise Fail('Estás bloqueado en esta sala')
    if not member:
        if code and (now() > r['code']['exp'] or r['code']['uses'] < 1): raise Fail('El código ha caducado o está agotado')
        if not code and not r['pub']: raise Fail('Sala privada: necesitas una invitación')
        if r['pass']:
            if not d.get('pass'): return w.tx({'t': 'needpass', 'id': d.get('id'), 'code': code})
            if not secrets.compare_digest(pw_hash(text_of(d['pass'], 100), r['pass']['salt']), r['pass']['hash']):
                raise Fail('Contraseña incorrecta')
    here = {c.u['id'] for c in in_room(r['id'])}
    if me not in here and len(here) >= r['max']: raise Fail('La sala está llena')
    if not member:
        r['members'].append(me)
        if code: r['code']['uses'] -= 1
        save()
    leave(w)
    w.room = r['id']
    w.tx({'t': 'joined', 'id': r['id'], 'name': r['name'], 'desc': r['desc'], 'role': role(r, me),
          'msgs': r['msgs'], 'code': None if role(r, me) == 'user' else r['code']})
    note(r['id'], w.u['name'] + ' ha entrado'); users(r['id']); lists()

FILE_RE = re.compile(r'data:(image/(png|jpeg|gif|webp)|application/(pdf|zip|msword|vnd\.[\w.-]+)|text/plain);base64,[A-Za-z0-9+/]+={0,2}')

def handle(w, d):
    t = d.get('t')
    if t == 'ping': return w.tx({'t': 'pong', 'ts': d.get('ts'), 'clients': len(online())})
    if t == 'hello':
        token = text_of(d.get('token'), 80)
        if len(token) < 20: raise Fail('Sesión no válida')
        color, status = str(d.get('color')), d.get('status')
        w.u = {'id': hashlib.sha256(token.encode()).hexdigest()[:16],
               'name': text_of(d.get('name'), 24) or 'Anónimo',
               'avatar': text_of(d.get('avatar'), 4) or '🙂',
               'color': color if re.fullmatch('#[0-9a-fA-F]{6}', color) else '#2f7bff',
               'status': status if status in ('conectado', 'ausente', 'ocupado') else 'conectado'}
        w.tx({'t': 'welcome', 'uid': w.u['id']})
        if w.room: users(w.room)
        return lists()
    if not w.u: raise Fail('Identifícate primero')
    me = w.u['id']
    if t == 'join': return join(w, d)
    if t == 'create':
        if sum(r['owner'] == me for r in rooms.values()) >= 10: raise Fail('Máximo 10 salas por usuario')
        i, p, salt = rid(10), text_of(d.get('pass'), 100), rid(16)
        rooms[i] = {'id': i, 'name': text_of(d.get('name'), 40) or 'Sala', 'desc': text_of(d.get('desc'), 120),
                    'pub': bool(d.get('pub')), 'pass': {'salt': salt, 'hash': pw_hash(p, salt)} if p else None,
                    'max': num(d.get('max'), 20, 2, 100), 'owner': me, 'mods': [], 'bans': [], 'members': [me],
                    'code': {'c': rid(8), 'exp': now() + 86400000, 'uses': 50}, 'msgs': []}
        save()
        return join(w, {'id': i})
    if t == 'dm':
        to, body = [c for c in online() if c.u['id'] == d.get('to')], text_of(d.get('text'), 2000)
        if not to: raise Fail('Usuario desconectado')
        obj = {'t': 'dm', 'from': w.u, 'to': d.get('to'), 'text': body, 'ts': now()}
        for c in {*to, w}: c.tx(obj)
        return
    r = rooms.get(w.room)
    if not r: raise Fail('No estás en ninguna sala')
    my = role(r, me)
    m = next((x for x in r['msgs'] if x['id'] == d.get('id')), None)
    if t == 'typing':
        for c in in_room(r['id']):
            if c is not w: c.tx({'t': 'typing', 'name': w.u['name']})
        return
    if t == 'msg':
        body, file = text_of(d.get('text'), 2000), None
        if d.get('file'):
            data = str(d['file'].get('data'))
            if not FILE_RE.fullmatch(data): raise Fail('Tipo de archivo no permitido')
            size = len(base64.b64decode(data.split(',')[1]))
            if size > FILE_MAX: raise Fail('El archivo supera 2 MB')
            file = {'name': text_of(d['file'].get('name'), 80), 'size': size, 'data': data}
        if not body and not file: return
        q = next((x for x in r['msgs'] if x['id'] == d.get('reply')), None)
        obj = {'id': rid(12), 'cid': text_of(d.get('cid'), 20), 'u': w.u, 'text': body, 'file': file, 'ts': now(),
               'reply': f"{q['u']['name']}: {q['text'] or q['file']['name']}"[:80] if q else None}
        r['msgs'].append(obj)
        while len(r['msgs']) > 300 or sum(x['file']['size'] for x in r['msgs'] if x['file']) > 20e6:
            r['msgs'].pop(0)
        save()
        return emit(r['id'], {'t': 'msg', 'm': obj})
    if t in ('edit', 'del'):
        if not m or (m['u']['id'] != me and not (t == 'del' and my != 'user')): raise Fail('Sin permiso')
        if t == 'del': r['msgs'].remove(m)
        else: m['text'], m['edited'] = text_of(d.get('text'), 2000), True
        save()
        return emit(r['id'], {'t': 'del', 'id': m['id']} if t == 'del' else {'t': 'edit', 'm': m})
    if my == 'user': raise Fail('Solo administración o moderación')
    if t == 'invite':
        r['code'] = {'c': rid(8), 'exp': now() + num(d.get('mins'), 1440, 1, 43200) * 60000,
                     'uses': num(d.get('uses'), 50, 1, 500)}
        save()
        return w.tx({'t': 'code', 'code': r['code']})
    if t == 'close':
        if my != 'admin': raise Fail('Solo el administrador')
        for c in in_room(r['id']):
            c.tx({'t': 'left', 'why': 'La sala se ha cerrado'}); c.room = None
        del rooms[r['id']]
        save()
        return lists()
    if t == 'mod':
        uid, act = text_of(d.get('uid'), 16), d.get('act')
        if uid in (r['owner'], me): raise Fail('Acción no permitida')
        if my != 'admin' and (act == 'mod' or uid in r['mods']): raise Fail('Solo el administrador')
        if act == 'mod':
            if uid in r['mods']: r['mods'].remove(uid)
            else: r['mods'].append(uid)
        elif act == 'unban':
            r['bans'] = [b for b in r['bans'] if b['id'] != uid]
        elif act in ('kick', 'ban'):
            targets = [c for c in in_room(r['id']) if c.u['id'] == uid]
            if act == 'ban': r['bans'].append({'id': uid, 'name': targets[0].u['name'] if targets else uid})
            r['members'] = [x for x in r['members'] if x != uid]
            for c in targets:
                c.tx({'t': 'left', 'why': 'Te han bloqueado' if act == 'ban' else 'Te han expulsado'}); c.room = None
        save(); users(r['id']); lists()

class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    def log_message(self, *args): pass

    def do_GET(self):
        if self.headers.get('Upgrade', '').lower() == 'websocket': return self.websocket()
        if urlparse(self.path).path != '/': return self.send_error(404)
        with open(os.path.join(ROOT, 'public', 'index.html'), 'rb') as f: page = f.read()
        self.send_response(200)
        for k, v in (('Content-Type', 'text/html; charset=utf-8'), ('Content-Length', str(len(page))),
                     ('X-Content-Type-Options', 'nosniff'), ('Referrer-Policy', 'no-referrer')):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(page)

    def read(self, n):
        data = self.rfile.read(n)
        if len(data) < n: raise ConnectionError
        return data

    def websocket(self):
        key, origin = self.headers.get('Sec-WebSocket-Key'), self.headers.get('Origin')
        if not key or (origin and urlparse(origin).netloc != self.headers.get('Host')):
            return self.send_error(403)
        accept = hashlib.sha1((key + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()
        self.send_response(101)
        self.send_header('Upgrade', 'websocket')
        self.send_header('Connection', 'Upgrade')
        self.send_header('Sec-WebSocket-Accept', base64.b64encode(accept).decode())
        self.end_headers()
        self.close_connection = True
        self.connection.settimeout(90)
        w = Client(self.connection)
        with LOCK: clients.add(w)
        buf = b''
        try:
            while True:
                a, b = self.read(2)
                opcode, n = a & 15, b & 127
                if n == 126: n = struct.unpack('!H', self.read(2))[0]
                elif n == 127: n = struct.unpack('!Q', self.read(8))[0]
                if not b & 128 or n + len(buf) > MSG_MAX: break
                mask, data = self.read(4), self.read(n)
                key_bytes = (mask * (n // 4 + 1))[:n]
                data = (int.from_bytes(data, 'big') ^ int.from_bytes(key_bytes, 'big')).to_bytes(n, 'big')
                if opcode == 8: break
                if opcode == 9: w.put(10, data)
                if opcode > 7: continue
                buf += data
                if not a & 128: continue
                raw, buf = buf, b''
                with LOCK:
                    try:
                        w.hits = [x for x in w.hits if time.time() - x < 10] + [time.time()]
                        if len(w.hits) > 40: raise Fail('Demasiados mensajes, espera unos segundos')
                        handle(w, json.loads(raw))
                    except Fail as e:
                        w.tx({'t': 'err', 'text': str(e)})
                    except Exception as e:
                        print('Error:', repr(e))
                        w.tx({'t': 'err', 'text': 'Error interno'})
        except (OSError, ValueError):
            pass
        finally:
            with LOCK:
                clients.discard(w)
                if w.u: leave(w); lists()
            w.put(None, b'')

if __name__ == '__main__':
    threading.Thread(target=saver, daemon=True).start()
    print(f'NETCHAT en http://localhost:{PORT}')
    ThreadingHTTPServer(('0.0.0.0', PORT), Handler).serve_forever()
