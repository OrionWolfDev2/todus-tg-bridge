"""Minimal asyncio XMPP client for the toDus 2.x protocol (im.todus.cu:1756).

Wire protocol (reverse-engineered from toDus 2.1.2 APK — Smack fork):
  stream:  <stream:stream to='im.todus.cu' xmlns='jc' xmlns:stream='x1' version='1.0'>
  SASL:    <ah xmlns='ah:ns' e='PLAIN'>base64(\\0user\\0token)</ah> -> <ok xmlns='x2'/>
  bind:    <b1 xmlns='x4'><resource>md5(user)_Android</resource></b1>
  session: <s1 xmlns='x5'/>
  message: <m xmlns='jc' t='c|gc' o='to' f='from' i='uuid'><b>text</b>...</m>
  presence:<p xmlns='jc'/>
  iq:      <iq xmlns='jc' t='get|set' o='to' i='id'><query xmlns='...'/></iq>

Extensions used by the bridge:
  media:      image:n / audio:n / video:n / voice:n / file:n / gif:n (attr-style)
  reply:      <forwarded xmlns='urn:xmpp:forward:0'><m ...original.../></forwarded>
  markers:    <k xmlns='x8'/> (markable), <rd xmlns='x8'/> (received)
  offline:    <todus_offline xmlns='jc' ts='...'/> extension + <todus_end_offline/>
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import ssl
import time
import uuid
import xml.sax.saxutils as su

log = logging.getLogger('todus.xmpp')

HOST = 'im.todus.cu'
PORT = 1756
MUC_SERVICE = 'muclight.im.todus.cu'
DOMAIN = 'im.todus.cu'

MEDIA_NS = {
    'image': 'image:n', 'audio': 'audio:n', 'video': 'video:n',
    'voice': 'voice:n', 'file': 'file:n', 'gif': 'gif:n',
}


def xml_escape(s: str) -> str:
    return su.escape(s or '', {'"': '&quot;'})


def attrs_str(d: dict) -> str:
    return ''.join(f' {k}="{xml_escape(str(v))}"' for k, v in d.items() if v is not None and v != '')


class StreamParser:
    """Incremental XML parser producing depth-1 elements under the stream."""

    def __init__(self, on_element):
        import xml.parsers.expat
        self.parser = xml.parsers.expat.ParserCreate(namespace_separator=' ')
        self.parser.StartElementHandler = self._start
        self.parser.EndElementHandler = self._end
        self.parser.CharacterDataHandler = self._data
        self.on_element = on_element
        self.top = []       # depth-2 elements (direct children of stream)
        self.chain = []     # current element chain (depth >= 2)
        self.depth = 0

    def feed(self, data: bytes):
        self.parser.Parse(data, False)

    def _start(self, name, attrs):
        # name like 'jc m' (namespace local) or 'x1 stream' for the stream root
        parts = name.split(' ')
        ns, local = (parts[0], parts[1]) if len(parts) == 2 else ('', parts[0])
        self.depth += 1
        if self.depth == 1:
            return  # stream root
        el = {'ns': ns, 'name': local, 'attrs': dict(attrs),
              'children': [], 'text': '', 'parent': None}
        if self.depth == 2:
            self.top.append(el)
        else:
            parent = self.chain[-1] if self.chain else None
            if parent is not None:
                el['parent'] = parent
                parent['children'].append(el)
        self.chain.append(el)

    def _end(self, name):
        if self.depth == 1:
            self.depth -= 1
            if self.on_element:
                self.on_element(None)
            return
        if self.depth == 2 and self.top:
            el = self.top.pop()
            if self.on_element:
                try:
                    self.on_element(el)
                except Exception:
                    log.exception('error handling stream element')
        if self.chain:
            self.chain.pop()
        self.depth -= 1

    def _data(self, data):
        if self.chain:
            self.chain[-1]['text'] += data


def child(el, name, ns=None):
    if not el:
        return None
    for c in el['children']:
        if c['name'] == name and (ns is None or c['ns'] == ns):
            return c
    return None


def children(el, name, ns=None):
    if not el:
        return []
    return [c for c in el['children']
            if c['name'] == name and (ns is None or c['ns'] == ns)]


def el_to_xml(el, depth=0):
    """Re-serialize a parsed element (used to embed originals in <forwarded>)."""
    a = ''.join(f' {k}="{xml_escape(v)}"' for k, v in el['attrs'].items())
    inner = el_to_xml_inner(el)
    if not el['children'] and not el['text']:
        return f'<{el["name"]}{a}/>'
    return f'<{el["name"]}{a}>{inner}</{el["name"]}>'


def el_to_xml_inner(el):
    out = [xml_escape(el['text'])]
    for c in el['children']:
        out.append(el_to_xml(c))
    return ''.join(out)


class ToDusMessage:
    """Parsed toDus chat message."""

    def __init__(self):
        self.id = ''
        self.type = ''           # 'c' chat | 'gc' groupchat
        self.to = ''
        self.from_ = ''           # full JID (group: room@muclight/nick)
        self.body = ''
        self.media = None         # dict: kind, url, name, size, hash, width, height, thumb
        self.reply_to_id = ''     # original message id if this is a reply
        self.reply_xml = ''       # raw original <m> element xml (for re-embedding)
        self.timestamp = None     # from todus_offline ts
        self.raw = None
        self.offline = False
        self.end_offline = False

    @property
    def sender_bare(self):
        f = self.from_ or ''
        return f.split('/')[0]

    @property
    def muc_nick(self):
        f = self.from_ or ''
        return f.split('/')[1] if '/' in f else ''

    def __repr__(self):
        m = f'[{self.type}] {self.from_} -> {self.to} : {self.body[:40]!r}'
        if self.media:
            m += f' media={self.media["kind"]}'
        if self.reply_to_id:
            m += f' reply={self.reply_to_id}'
        return m


class ToDusXMPP:
    def __init__(self, number: str, on_message=None, on_event=None):
        self.number = number
        self.token = None
        self.resource = hashlib.md5(number.encode()).hexdigest() + '_Android'
        self.on_message = on_message    # async callback(ToDusMessage)
        self.on_event = on_event        # async callback(str event, data)
        self.reader = None
        self.writer = None
        self.jid = f'{number}@{DOMAIN}/{self.resource}'
        self.iq_waiters = {}
        self.connected = False
        self._tasks = []

    # ---------------- low level ----------------

    async def _send(self, text: str):
        log.debug('>> %s', text[:250])
        self.writer.write(text.encode())
        await self.writer.drain()

    async def connect(self, token: str):
        self.token = token
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        log.info('connecting to %s:%d', HOST, PORT)
        self.reader, self.writer = await asyncio.open_connection(
            HOST, PORT, ssl=ctx, server_hostname=HOST)

        ready = asyncio.Event()
        parsed = {'features': None}

        def on_el(el):
            if el is None:
                return
            if el['name'] == 'features':
                parsed['features'] = el
                ready.set()

        self.parser = StreamParser(on_el)
        recv_task = asyncio.create_task(self._recv_loop())
        await self._send(
            "<?xml version='1.0'?><stream:stream to='im.todus.cu' "
            "xmlns='jc' xmlns:stream='x1' version='1.0'>")
        await asyncio.wait_for(ready.wait(), 20)
        feats = parsed['features']
        es_el = child(feats, 'es', 'x2')
        mechs = [c['text'] for c in children(es_el, 'e')]
        log.info('server mechanisms: %s', mechs)
        if 'PLAIN' not in mechs:
            raise RuntimeError('server does not offer SASL PLAIN')

        # SASL PLAIN
        auth = base64.b64encode(
            f'\0{self.number}\0{self.token}'.encode()).decode()
        ready.clear()
        parsed['sasl'] = None

        def on_el2(el):
            if el is None:
                return
            if el['name'] in ('ok', 'failure'):
                parsed['sasl'] = el
                ready.set()

        self.parser.on_element = on_el2
        await self._send(f"<ah xmlns='ah:ns' e='PLAIN'>{auth}</ah>")
        await asyncio.wait_for(ready.wait(), 20)
        if parsed['sasl']['name'] != 'ok':
            raise RuntimeError('SASL failed: ' + el_to_xml(parsed['sasl']))
        log.info('SASL PLAIN OK')

        # stream restart
        ready.clear()
        parsed['features2'] = None

        def on_el3(el):
            if el is None:
                return
            if el['name'] == 'features':
                parsed['features2'] = el
                ready.set()

        self.parser.on_element = on_el3
        await self._send(
            "<?xml version='1.0'?><stream:stream to='im.todus.cu' "
            "xmlns='jc' xmlns:stream='x1' version='1.0'>")
        await asyncio.wait_for(ready.wait(), 20)
        feats2 = parsed['features2']
        log.debug('features2: %s', el_to_xml(feats2)[:300])

        # bind if offered
        if child(feats2, 'b1', 'x4'):
            res = await self._iq(
                f"<b1 xmlns='x4'><resource>{self.resource}</resource></b1>",
                t='set')
            jid_el = child(res, 'b1', 'x4')
            if jid_el is not None and 'o' in jid_el['attrs']:
                self.jid = jid_el['attrs']['o']
            log.info('bound: %s', self.jid)
        if child(feats2, 's1', 'x5'):
            await self._iq("<s1 xmlns='x5'/>", t='set')
            log.info('session established')

        # presence
        await self._send("<p xmlns='jc'/>")
        self.connected = True

        # main handler mode
        self.parser.on_element = self._on_stream_element
        log.info('✅ connected as %s', self.jid)
        if self.on_event:
            asyncio.ensure_future(self.on_event('connected', None))

    async def _recv_loop(self):
        try:
            while True:
                data = await self.reader.read(65536)
                if not data:
                    log.warning('stream closed by server')
                    break
                log.debug('<< %s', data[:250])
                self.parser.feed(data)
        except (ConnectionError, ssl.SSLError, asyncio.IncompleteReadError) as e:
            log.warning('recv loop ended: %r', e)
        except Exception:
            log.exception('recv loop crashed')
        finally:
            self.connected = False
            if self.on_event:
                asyncio.ensure_future(self.on_event('disconnected', None))

    # ---------------- stream element routing ----------------

    def _on_stream_element(self, el):
        if el is None:
            return
        name = el['name']
        if name == 'm':
            asyncio.ensure_future(self._handle_message(el))
        elif name == 'iq':
            iid = el['attrs'].get('i')
            if iid in self.iq_waiters and not self.iq_waiters[iid].done():
                self.iq_waiters[iid].set_result(el)
        elif name == 'p':
            pass  # presence
        else:
            log.debug('unhandled element: %s', el['name'])

    async def _handle_message(self, el):
        msg = self._parse_message(el)
        if msg is None:
            return
        if msg.end_offline and self.on_event:
            await self.on_event('offline_end', None)
            return
        # send received marker
        if msg.id and not msg.offline:
            try:
                await self._send(
                    f"<m xmlns='jc' t='c' o='{xml_escape(msg.from_)}' "
                    f"i='{uuid.uuid4()}'><rd xmlns='x8' o='{xml_escape(msg.id)}'/></m>")
            except Exception:
                pass
        if self.on_message:
            try:
                await self.on_message(msg)
            except Exception:
                log.exception('message handler error')

    def _parse_message(self, el) -> ToDusMessage | None:
        msg = ToDusMessage()
        msg.raw = el
        msg.id = el['attrs'].get('i', '')
        msg.type = el['attrs'].get('t', '')
        msg.to = el['attrs'].get('o', '')
        msg.from_ = el['attrs'].get('f', '')
        b = child(el, 'b')
        if b is not None:
            msg.body = b['text']
        # offline wrapper
        off = child(el, 'todus_offline', 'jc')
        if off is not None:
            msg.offline = True
            ts = off['attrs'].get('ts')
            if ts:
                try:
                    msg.timestamp = int(ts)
                except ValueError:
                    pass
        if child(el, 'todus_end_offline', 'jc') is not None or el['attrs'].get('i', '') == 'todus_end_offline':
            msg.end_offline = True
            return msg
        # media extensions (attribute style)
        for kind, ns in MEDIA_NS.items():
            m = child(el, kind, ns)
            if m is not None:
                a = m['attrs']
                msg.media = {
                    'kind': kind,
                    'url': a.get('url', ''),
                    'name': a.get('n', ''),
                    'size': int(a.get('s', 0) or 0),
                    'hash': a.get('h', ''),
                    'width': int(a.get('w', 0) or 0),
                    'height': int(a.get('he', 0) or 0),
                    'thumb': a.get('tnail', ''),
                }
                break
        # reply: standard Forwarded containing original <m>
        fwd = child(el, 'forwarded', 'urn:xmpp:forward:0')
        if fwd is not None:
            orig = child(fwd, 'm')
            if orig is not None:
                msg.reply_xml = el_to_xml(orig)
                msg.reply_to_id = orig['attrs'].get('i', '')
        return msg

    # ---------------- IQ ----------------

    async def _iq(self, payload_xml: str, t='get', to=None, timeout=25) -> dict:
        iid = uuid.uuid4().hex[:20]
        fut = asyncio.get_event_loop().create_future()
        self.iq_waiters[iid] = fut
        to_attr = f" o='{xml_escape(to)}'" if to else ''
        await self._send(
            f"<iq xmlns='jc' t='{t}'{to_attr} i='{iid}'>{payload_xml}</iq>")
        try:
            res = await asyncio.wait_for(fut, timeout)
        finally:
            self.iq_waiters.pop(iid, None)
        if res['attrs'].get('t') == 'error':
            err = child(res, 'er') or child(res, 'error')
            raise RuntimeError(f'IQ error: {el_to_xml(err)[:200] if err is not None else el_to_xml(res)[:300]}')
        return res

    # ---------------- high level API ----------------

    async def send_message(self, to_jid: str, body: str, msg_type='gc',
                           media: dict | None = None, reply_xml: str | None = None,
                           mid: str | None = None) -> str:
        mid = mid or uuid.uuid4().hex
        parts = [f"<m xmlns='jc' t='{msg_type}' o='{xml_escape(to_jid)}' i='{mid}'>"]
        if body is not None:
            parts.append(f'<b>{xml_escape(body)}</b>')
        if media:
            kind = media['kind']
            ns = MEDIA_NS.get(kind, 'file:n')
            a = {
                'i': media.get('id', mid),
                'mi': mid,
                'url': media.get('url', ''),
                'n': media.get('name', ''),
                's': str(media.get('size', 0)),
                'h': media.get('hash', ''),
            }
            if kind in ('image', 'gif', 'video'):
                a['w'] = str(media.get('width', 0))
                a['he'] = str(media.get('height', 0))
            if media.get('thumb'):
                a['tnail'] = media['thumb']
            parts.append(f'<{kind} xmlns="{ns}"{attrs_str(a)}/>')
        if reply_xml:
            parts.append(
                f"<forwarded xmlns='urn:xmpp:forward:0'>{reply_xml}</forwarded>")
        parts.append("<k xmlns='x8'/>")   # markable
        parts.append('</m>')
        await self._send(''.join(parts))
        return mid

    async def get_upload_url(self, file_type: int, size: int, room: str | None = None,
                             persistent=False) -> tuple[str, str]:
        """Returns (put_url, get_url). file_type: 5=image 6=audio 7=video."""
        res = await self._iq(
            f"<query xmlns='todus:purl' type='{file_type}' "
            f"persistent='{str(persistent).lower()}' size='{size}' "
            f"room='{xml_escape(room or '')}'/>", t='get')
        q = child(res, 'query', 'todus:purl')
        if q is None:
            raise RuntimeError('purl response missing query: ' + el_to_xml(res)[:300])
        status = q['attrs'].get('status')
        if status != '200':
            raise RuntimeError(f'purl status {status}')
        return q['attrs']['put'], q['attrs']['get']

    async def get_download_url(self, url: str) -> str:
        """Exchange a stored media url for a fresh download url."""
        res = await self._iq(
            f"<query xmlns='todus:gurl' url='{xml_escape(url)}'/>", t='get')
        q = child(res, 'query', 'todus:gurl')
        if q is None:
            raise RuntimeError('gurl response missing query')
        return q['attrs'].get('url', '')

    # ---- groups (MUC Light) ----

    async def create_group(self, name: str, occupants: list[str],
                           subject: str = '') -> str:
        group_id = uuid.uuid4().hex
        room = f'{group_id}@{MUC_SERVICE}'
        occ = ''.join(
            f"<user affiliation='member'>{xml_escape(u)}</user>" for u in occupants)
        xml = (f"<query xmlns='x16'><configuration>"
               f"<roomname>{xml_escape(name)}</roomname>"
               f"<subject>{xml_escape(subject)}</subject></configuration>"
               f"<occupants>{occ}</occupants></query>")
        await self._iq(xml, t='set', to=room)
        return room

    async def add_members(self, room: str, members: list[str]):
        lst = ','.join(xml_escape(m) for m in members)
        await self._iq(
            f"<query xmlns='td:g:add_occupant' new_occupants='{lst}'/>",
            t='set', to=room)

    async def get_members(self, room: str) -> dict:
        res = await self._iq("<query xmlns='x11'/>", t='get', to=room)
        q = child(res, 'query', 'x11')
        members = {}
        for u in children(q, 'user'):
            members[u['text']] = u['attrs'].get('affiliation', 'member')
        return members

    async def my_groups(self, limit=50, offset=0) -> dict:
        res = await self._iq(
            f"<query xmlns='todus:muclight:my_mucs:2' limit='{limit}' offset='{offset}'/>",
            t='get', to=MUC_SERVICE)
        q = child(res, 'query', 'todus:muclight:my_mucs:2')
        groups = {}
        for u in children(q, 'user'):
            groups[u['text']] = u['attrs'].get('affiliation', 'member')
        return groups

    async def change_group_config(self, room: str, name=None, subject=None):
        inner = ''
        if name is not None:
            inner += f'<roomname>{xml_escape(name)}</roomname>'
        if subject is not None:
            inner += f'<subject>{xml_escape(subject)}</subject>'
        await self._iq(f"<query xmlns='x10'>{inner}</query>", t='set', to=room)

    # ---- offline ----

    async def fetch_offline(self):
        await self._send("<p xmlns='jc' type='xa'><status>offline</status></p>")
        await self._send("<iq xmlns='jc' t='get' i='offline-1'>"
                         "<query xmlns='t:offline'/></iq>")

    async def ack_offline(self):
        await self._iq("<query xmlns='t:offline:del'/>", t='set')

    async def disconnect(self):
        try:
            await self._send('</stream:stream>')
        except Exception:
            pass
        try:
            self.writer.close()
            await self.writer.wait_closed()
        except Exception:
            pass
        self.connected = False
