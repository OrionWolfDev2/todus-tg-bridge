"""Telegram ↔ toDus bridge.

Messages from a Telegram group are relayed to a linked toDus group and
vice-versa, with the format `Nombre: mensaje` (media: `Nombre:` plus the
file, or `Nombre: caption`). Replies are threaded across the bridge.

Commands:
  Telegram:  /id                 -> replies with the group id
             /help
  toDus:     /bridge <tg_id>     -> links this group with the TG group
             /unlink             -> removes the link
             /id                 -> replies with the toDus room jid
             /help
"""
from __future__ import annotations

import asyncio
import logging
import mimetypes
import os
import re
import sys
import tempfile
import time

from telethon import TelegramClient, events
from telethon.sessions import StringSession
from telethon.tl.types import (
    MessageMediaDocument, MessageMediaPhoto,
    DocumentAttributeVideo, DocumentAttributeAudio, DocumentAttributeSticker,
    DocumentAttributeAnimated, DocumentAttributeFilename)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from todus.client import ToDusClient
from todus.xmpp import xml_escape, DOMAIN
from db import BridgeDB

log = logging.getLogger('bridge')

# ----------------------------------------------------------------------------
# config (env)

BOT_TOKEN = os.environ.get('TG_BOT_TOKEN', '')
API_ID = int(os.environ.get('TG_API_ID', '2040'))
API_HASH = os.environ.get('TG_API_HASH', 'b18441a1ff607e10a989891a5462e627')
TODUS_NUMBER = os.environ.get('TODUS_NUMBER', '')
TODUS_PASSWD = os.environ.get('TODUS_PASSWD', '')
DB_PATH = os.environ.get('DB_PATH', os.path.join(
    os.path.dirname(os.path.abspath(__file__)), 'bridge.db'))
STATE_PATH = os.environ.get('TODUS_STATE_PATH',
                            DB_PATH + f'.state-{TODUS_NUMBER}')
RUN_SECONDS = int(os.environ.get('BRIDGE_RUN_SECONDS', '0'))  # 0 = forever

TELEGRAM_MAX_DL = 19 * 1024 * 1024   # bots download limit ~20MB
TODUS_MAX_UL = 64 * 1024 * 1024


class Bridge:
    def __init__(self):
        self.db = BridgeDB(DB_PATH)
        self.tg = None
        self.bot_id = None
        self.todus = ToDusClient(TODUS_NUMBER, TODUS_PASSWD or None,
                                 state_path=STATE_PATH)
        self.tg_media_dir = tempfile.mkdtemp(prefix='tg_media_')
        self._stopping = False
        self._started_at = 0

    # ------------------------------------------------------------------ util

    def tg_display_name(self, sender) -> str:
        if sender is None:
            return 'Telegram'
        parts = [sender.first_name or '', sender.last_name or '']
        name = ' '.join(p for p in parts if p).strip()
        if not name and getattr(sender, 'username', None):
            name = '@' + sender.username
        if not name:
            name = f'user{sender.id}'
        return name

    def todus_display_name(self, msg) -> str:
        nick = msg.muc_nick
        if not nick:
            return 'toDus'
        cached = self.db.get_name(nick) or self.db.get_name(f'{nick}@{DOMAIN}')
        if cached:
            return cached
        return nick

    def fmt(self, name: str, text: str | None) -> str:
        """`**Nombre:** mensaje` — bold renders in toDus (Markwon) and TG (md)."""
        safe = re.sub(r'[*_`\[\]~|]', '', name or '').strip() or 'Usuario'
        return f'**{safe}:** {text}' if text else f'**{safe}:**'

    # ---------------------------------------------------------------- setup

    async def start(self):
        self._started_at = time.time()
        # -- telegram bot
        self.tg = TelegramClient(StringSession(''), API_ID, API_HASH)
        self.tg.parse_mode = 'md'   # render **Nombre:** as bold
        await self.tg.start(bot_token=BOT_TOKEN)
        me = await self.tg.get_me()
        self.bot_id = me.id
        log.info('telegram bot: @%s (id=%s)', me.username, me.id)

        self.tg.add_event_handler(self._on_tg_message,
                                  events.NewMessage())
        self.tg.add_event_handler(self._on_tg_edited, events.MessageEdited())

        # -- toDus
        await self.todus.connect(on_message=self._on_todus_message)
        await self.todus.fetch_offline()
        log.info('todus connected as %s', TODUS_NUMBER)

        # cache roster names for pretty display (server may not support roster)
        try:
            roster = await self.todus.xmpp.get_roster()
            for jid, name in roster.items():
                if name:
                    self.db.set_name(jid, name)
                    self.db.set_name(jid.split('@')[0], name)
            log.info('roster: %d contacts', len(roster))
        except Exception:
            log.info('roster not available; using seeded names')

        # seeded names: TODUS_NAMES="5350321300:Miguel,5363285436:Juan Miguel"
        names_env = os.environ.get('TODUS_NAMES', '')
        for pair in names_env.split(','):
            if ':' in pair:
                num, name = pair.split(':', 1)
                num, name = num.strip(), name.strip()
                if num and name:
                    self.db.set_name(num, name)
                    self.db.set_name(f'{num}@{DOMAIN}', name)
                    log.info('seeded name %s -> %s', num, name)

    async def run(self):
        await self.start()
        auth_failures = 0
        try:
            if RUN_SECONDS > 0:
                while not self._stopping:
                    await asyncio.sleep(10)
                    if RUN_SECONDS and self._started_at + RUN_SECONDS < time.time():
                        log.info('run window finished; shutting down gracefully')
                        break
                    # health check / reconnect
                    if not self.todus.xmpp or not self.todus.xmpp.connected:
                        log.warning('todus disconnected; reconnecting')
                        try:
                            await self.todus.connect(on_message=self._on_todus_message)
                            await self.todus.fetch_offline()
                            auth_failures = 0
                        except Exception as e:
                            log.exception('todus reconnect failed')
                            if 'no valid JWT' in str(e):
                                auth_failures += 1
                                if auth_failures >= 3:
                                    log.error('JWT expired and not refreshable '
                                              'from here; exiting (cron/self-'
                                              'dispatch will retry)')
                                    break
            else:
                while not self._stopping:
                    await asyncio.sleep(10)
                    if not self.todus.xmpp or not self.todus.xmpp.connected:
                        log.warning('todus disconnected; reconnecting')
                        try:
                            await self.todus.connect(on_message=self._on_todus_message)
                            await self.todus.fetch_offline()
                        except Exception:
                            log.exception('todus reconnect failed')
        finally:
            await self.stop()

    async def stop(self):
        self._stopping = True
        try:
            await self.todus.disconnect()
        except Exception:
            pass
        try:
            await self.tg.disconnect()
        except Exception:
            pass

    # ------------------------------------------------------------- telegram

    async def _on_tg_message(self, event):
        msg = event.message
        chat_id = event.chat_id
        if msg.out:
            return
        # ignore own bot messages (bots don't normally receive them, but be safe)
        if event.sender_id == self.bot_id:
            return
        text = (msg.message or '').strip()

        # ---- commands
        if text.startswith('/'):
            await self._tg_command(event, text)
            return

        bridge = self.db.get_bridge(tg_chat_id=chat_id)
        if not bridge:
            return  # group not bridged

        sender = await event.get_sender()
        name = self.tg_display_name(sender)
        room = bridge['todus_room']

        # reply threading
        reply_xml = None
        if msg.reply_to_msg_id:
            m = self.db.tg_to_todus(bridge['id'], msg.reply_to_msg_id)
            if m and m.get('reply_xml'):
                reply_xml = m['reply_xml']

        # ---- media?
        media = msg.media
        try:
            kind, data, fname, extra = await self._tg_extract_media(event, media)
        except Exception:
            log.exception('TG media extraction failed')
            await event.reply('❌ La multimedia no pudo reenviarse a toDus.')
            return
        if kind and data is not None:
            if len(data) > TODUS_MAX_UL:
                await event.reply(
                    f'⚠️ **{name}:** [archivo demasiado grande para toDus '
                    f'({len(data) // (1024 * 1024)} MB)]')
                return
            body = self.fmt(name, text)
            try:
                mid = await self.todus.send_group_media(
                    room, kind, data, fname, body,
                    reply_xml=reply_xml,
                    width=extra.get('width', 0), height=extra.get('height', 0),
                    duration=extra.get('duration', 0))
                self.db.map_message(bridge['id'], msg.id, mid)
            except Exception as e:
                log.exception('send to todus failed')
                await event.reply(f'❌ Error enviando a toDus: {e}')
            return

        # ---- plain text
        if text:
            body = self.fmt(name, text)
            try:
                mid = await self.todus.send_group_text(room, body, reply_xml=reply_xml)
                self.db.map_message(bridge['id'], msg.id, mid)
            except Exception as e:
                log.exception('send text to todus failed')
                await event.reply(f'❌ Error enviando a toDus: {e}')

    async def _tg_extract_media(self, event, media):
        """Return (kind, bytes, filename, extra) or (None, None, None, None)."""
        if media is None:
            return None, None, None, {}
        if isinstance(media, MessageMediaPhoto) and media.photo:
            data = await event.download_media(file=self.tg_media_dir)
            if data:
                with open(data, 'rb') as f:
                    blob = f.read()
                os.unlink(data)
                w = h = 0
                for s in (media.photo.sizes or []):
                    if getattr(s, 'w', 0):
                        w, h = s.w, getattr(s, 'h', 0) or 0
                return 'image', blob, 'foto.jpg', {'width': w, 'height': h}

        if isinstance(media, MessageMediaDocument) and media.document:
            doc = media.document
            if doc.size > TELEGRAM_MAX_DL:
                # too big: send note instead
                return 'too_big', None, None, {}
            mime = doc.mime_type or 'application/octet-stream'
            attrs = doc.attributes
            fname = next((a.file_name for a in attrs
                          if isinstance(a, DocumentAttributeFilename)), None)
            path = await event.download_media(file=self.tg_media_dir)
            if not path:
                return None, None, None, {}
            with open(path, 'rb') as f:
                blob = f.read()
            os.unlink(path)

            is_sticker = any(isinstance(a, DocumentAttributeSticker) for a in attrs)
            is_animated = any(isinstance(a, DocumentAttributeAnimated) for a in attrs)
            audio_attr = next((a for a in attrs
                               if isinstance(a, DocumentAttributeAudio)), None)
            if is_sticker and mime in ('image/webp', 'application/x-tgsticker'):
                if mime == 'application/x-tgsticker':
                    # lottie sticker: convert via ffmpeg
                    blob, fname = await self._convert_media(path, blob, fname, 'sticker.tgs', '.png')
                else:
                    blob, fname = await self._convert_media(path, blob, fname, 'sticker.webp', '.png')
                return 'image', blob, fname, {}
            if is_animated or mime == 'image/gif':
                return 'video', blob, fname or 'animacion.mp4', {}
            if mime.startswith('image/'):
                return 'image', blob, fname or 'imagen', {}
            if mime.startswith('video/'):
                va = next((a for a in attrs if isinstance(a, DocumentAttributeVideo)), None)
                return 'video', blob, fname or 'video.mp4', {
                    'width': va.w if va else 0, 'height': va.h if va else 0,
                    'duration': va.duration if va else 0}
            if audio_attr is not None and audio_attr.voice:
                return 'voice', blob, fname or 'nota_de_voz.ogg', {
                    'duration': audio_attr.duration}
            if mime.startswith('audio/'):
                return 'audio', blob, fname or 'audio', {
                    'duration': audio_attr.duration if audio_attr else 0}
            return 'file', blob, fname or 'archivo', {}
        return None, None, None, {}

    async def _convert_media(self, path, blob, fname, fallback_name, ext):
        """Convert webp/tgs stickers to png using ffmpeg."""
        try:
            src = os.path.join(self.tg_media_dir, fallback_name)
            with open(src, 'wb') as f:
                f.write(blob)
            out = src + '.png'
            proc = await asyncio.create_subprocess_exec(
                'ffmpeg', '-y', '-i', src, out,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL)
            await asyncio.wait_for(proc.wait(), 30)
            with open(out, 'rb') as f:
                return f.read(), (fname or fallback_name).rsplit('.', 1)[0] + '.png'
        except Exception:
            log.exception('sticker conversion failed')
            return blob, fname

    async def _tg_command(self, event, text):
        chat_id = event.chat_id
        cmd = text.split()[0].split('@')[0].lower()
        arg = text.split(None, 1)[1].strip() if len(text.split(None, 1)) > 1 else ''

        if cmd == '/id':
            await event.reply(
                f'🆔 ID de este grupo: `{chat_id}`\n\n'
                f'Para vincularlo con un grupo de toDus, escribe en el grupo '
                f'de toDus:\n`/bridge {chat_id}`')
        elif cmd == '/help':
            await event.reply(
                '🌉 **Puente toDus ↔ Telegram**\n\n'
                '• Los mensajes de este grupo llegan al grupo de toDus vinculado '
                'y viceversa, con el formato `Nombre: mensaje`.\n'
                '• Fotos, videos, audios y notas de voz se reenvían.\n'
                '• Si respondes a un mensaje, la respuesta llega al otro lado '
                'como respuesta (mantiene el hilo).\n\n'
                'Comandos:\n'
                '• `/id` — muestra el ID de este grupo\n'
                '• En toDus: `/bridge <id>` — vincula los grupos\n'
                '• En toDus: `/unlink` — desvincula')
        elif cmd == '/unlink':
            if self.db.unlink(tg_chat_id=chat_id):
                await event.reply('✅ Grupo desvinculado de toDus.')

    async def _on_tg_edited(self, event):
        # edits are not synced to toDus (toDus has no edit-relay support here)
        pass

    # --------------------------------------------------------------- toDus

    async def _on_todus_message(self, msg):
        # ignore private messages
        if msg.type != 'gc':
            return
        # groupchat: 'from' = room@muclight.im.todus.cu/nick (per APK MessageManager)
        room = msg.sender_bare
        if not room or '@' not in room:
            return
        # loop guard: own messages
        sender_nick = msg.muc_nick
        if sender_nick == TODUS_NUMBER:
            return
        text = (msg.body or '').strip()
        log.info('todus msg from %s in %s: %r%s%s',
                 sender_nick, room, text[:60],
                 f' media={msg.media["kind"]}' if msg.media else '',
                 f' reply_to={msg.reply_to_id[:12]}…' if msg.reply_to_id else '')

        # ---- commands in toDus group (handled even if not linked yet)
        if text.startswith('/'):
            await self._todus_command(msg, text)
            return

        bridge = self.db.get_bridge(todus_room=room)
        if not bridge:
            return

        name = self.todus_display_name(msg)
        tg_chat = bridge['tg_chat_id']

        # reply threading: find original TG msg
        reply_to_tg = None
        if msg.reply_to_id:
            reply_to_tg = self.db.todus_to_tg(bridge['id'], msg.reply_to_id)

        # ---- media
        if msg.media:
            try:
                data = await self.todus.download_media(msg)
            except Exception:
                log.exception('todus media download failed')
                await self.todus.send_group_text(
                    room, self.fmt('Puente', f'⚠️ no pude descargar la multimedia de {name}'))
                return
            kind = msg.media['kind']
            fname = msg.media['name'] or f'media.{kind}'
            caption = self.fmt(name, text or None)
            try:
                tg_msg = await self._send_tg_media(
                    tg_chat, kind, data, fname, caption, reply_to_tg)
                if tg_msg:
                    self.db.map_message(bridge['id'], tg_msg.id, msg.id,
                                        reply_xml=self._build_reply_xml(msg))
            except Exception as e:
                log.exception('send to telegram failed')
                try:
                    await self.todus.send_group_text(
                        room, self.fmt('Puente', f'❌ error reenviando a Telegram: {e}'))
                except Exception:
                    pass
            return

        # ---- text
        if text:
            body = self.fmt(name, text)
            try:
                kw = {'reply_to': reply_to_tg} if reply_to_tg else {}
                tg_msg = await self.tg.send_message(tg_chat, body, **kw)
                self.db.map_message(bridge['id'], tg_msg.id, msg.id,
                                    reply_xml=self._build_reply_xml(msg))
            except Exception as e:
                log.exception('send text to telegram failed')

    def _build_reply_xml(self, msg):
        """Build the <forwarded> quote exactly like the APK / bridge-todus:
        inner <m> has o=room, f=member-author, t='gc', plus <delay> stamp."""
        from datetime import datetime, timezone
        room = msg.sender_bare
        author = msg.muc_nick or msg.from_
        i = xml_escape(msg.id)
        b = xml_escape(msg.body or '')
        media_attr = ''
        if msg.media:
            m = msg.media
            ns = {'image': 'image:n', 'audio': 'audio:n', 'video': 'video:n',
                  'voice': 'voice:n', 'file': 'file:n', 'gif': 'gif:n'}.get(m['kind'], 'file:n')
            media_attr = (f"<{m['kind']} xmlns='{ns}'"
                          f" i='{xml_escape(m.get('url', ''))}' mi='{i}'"
                          f" url='{xml_escape(m.get('url', ''))}'"
                          f" n='{xml_escape(m.get('name', ''))}'"
                          f" s='{m.get('size', 0)}'/>")
        ts_ms = msg.timestamp or int(time.time() * 1000)
        try:
            stamp = datetime.fromtimestamp(ts_ms / 1000, timezone.utc).isoformat(
                timespec='milliseconds')
        except Exception:
            stamp = datetime.now(timezone.utc).isoformat(timespec='milliseconds')
        inner = (f"<m xmlns='jc' o='{xml_escape(room)}' "
                 f"f='{xml_escape(author)}' i='{i}' t='gc'>"
                 f"<b>{b}</b>{media_attr}<k xmlns='x8'/></m>")
        return ("<forwarded xmlns='urn:xmpp:forward:0'>"
                f"<delay xmlns='urn:xmpp:delay' stamp='{stamp}'/>"
                f'{inner}</forwarded>')

    async def _send_tg_media(self, chat_id, kind, data, fname, caption,
                             reply_to=None):
        path = os.path.join(self.tg_media_dir, fname)
        with open(path, 'wb') as f:
            f.write(data)
        try:
            if kind in ('image', 'gif'):
                return await self.tg.send_file(
                    chat_id, path, caption=caption, reply_to=reply_to,
                    force_document=kind == 'gif' and fname.endswith('.gif'))
            if kind == 'video':
                return await self.tg.send_file(
                    chat_id, path, caption=caption, reply_to=reply_to,
                    supports_streaming=True)
            if kind == 'voice':
                return await self.tg.send_file(
                    chat_id, path, caption=caption, reply_to=reply_to,
                    voice_note=True)
            if kind == 'audio':
                return await self.tg.send_file(
                    chat_id, path, caption=caption, reply_to=reply_to,
                    attributes=[DocumentAttributeAudio(
                        duration=0, title=fname)])
            return await self.tg.send_file(
                chat_id, path, caption=caption, reply_to=reply_to)
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass

    async def _todus_command(self, msg, text):
        room = msg.sender_bare
        parts = text.split()
        cmd = parts[0].lower()
        arg = parts[1] if len(parts) > 1 else ''

        if cmd == '/bridge':
            try:
                tg_id = int(arg)
            except ValueError:
                await self.todus.send_group_text(
                    room, 'Puente: uso → /bridge <id_del_grupo_telegram>')
                return
            # ensure the bot is in that telegram group
            try:
                entity = await self.tg.get_entity(tg_id)
            except Exception:
                await self.todus.send_group_text(
                    room, f'Puente: ❌ no puedo acceder al grupo de Telegram {tg_id}. '
                          f'Agrega el bot al grupo primero.')
                return
            # one link per toDus room: replace previous if any
            self.db.unlink(todus_room=room)
            ok = self.db.link(tg_id, room)
            if ok:
                # make sure we keep presence in this room
                try:
                    await self.todus.xmpp.join_room(room)
                except Exception:
                    log.exception('join room failed')
                await self.todus.send_group_text(
                    room, 'Puente: ✅ Ambos grupos fueron vinculados. '
                          'Los mensajes fluirán entre Telegram y toDus.')
                await self.tg.send_message(
                    tg_id, '✅ Ambos grupos fueron vinculados. '
                           'Los mensajes fluirán entre Telegram y toDus.')
            else:
                await self.todus.send_group_text(
                    room, 'Puente: ℹ️ Ya existía un vínculo (uno por grupo).')
        elif cmd == '/unlink':
            if self.db.unlink(todus_room=room):
                await self.todus.send_group_text(room, 'Puente: ✅ Grupo desvinculado.')
        elif cmd == '/id':
            await self.todus.send_group_text(
                room, f'Puente: 🆔 ID de este grupo toDus: {room}')
        elif cmd == '/help':
            await self.todus.send_group_text(
                room, 'Puente: 🌉 Comandos: /bridge <id_telegram> | /unlink | /id')


def main():
    logging.basicConfig(
        level=os.environ.get('LOG_LEVEL', 'INFO'),
        format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    missing = []
    if not BOT_TOKEN:
        missing.append('TG_BOT_TOKEN')
    if not TODUS_NUMBER:
        missing.append('TODUS_NUMBER')
    if missing:
        log.error('missing env vars: %s', ', '.join(missing))
        sys.exit(1)
    b = Bridge()
    try:
        asyncio.run(b.run())
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
