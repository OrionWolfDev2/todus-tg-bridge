"""High-level toDus client: auth + XMPP + media upload/download."""
from __future__ import annotations

import asyncio
import io
import json
import logging
import mimetypes
import os
import time

import aiohttp

from .auth import TodusAuth, AuthError
from . import xmpp as tx
from .xmpp import ToDusXMPP, ToDusMessage

log = logging.getLogger('todus.client')


def _jwt_exp(token: str) -> int:
    """Real expiry parsed from the JWT payload (unix seconds); 0 if unknown."""
    import base64
    import json as _json
    try:
        p = token.split('.')[1]
        p += '=' * (-len(p) % 4)
        return int(_json.loads(base64.urlsafe_b64decode(p)).get('exp', 0))
    except Exception:
        return 0


class ToDusClient:
    def __init__(self, number: str, password: str | None = None,
                 token: str | None = None, state_path: str | None = None,
                 resource_suffix: str = '_bridge'):
        self.number = number
        self.password = password
        self.token = token
        self.token_expire = 0
        self.state_path = state_path
        self.resource_suffix = resource_suffix
        self.xmpp = None
        self.http = None
        self.on_message = None
        if state_path and os.path.exists(state_path):
            try:
                st = json.load(open(state_path))
            except Exception:
                st = {}
            self.password = self.password or st.get('passwd')
            self.token = self.token or st.get('token')
            self.token_expire = st.get('token_expire', 0)

    # ---------------- auth ----------------

    async def ensure_token(self, force: bool = False) -> str:
        """Token chain: valid cache → direct refresh → external TODUS_JWT.

        auth.todus.cu refuses token issuance from some datacenter ranges
        (GitHub Actions runners), so an externally-issued JWT (repo secret
        TODUS_JWT) is the fallback; XMPP itself is reachable from anywhere.
        """
        now = time.time()
        # 1) cached token with real remaining validity
        if not force and self.token:
            exp = _jwt_exp(self.token) or self.token_expire
            if exp - now > 600:
                if exp != self.token_expire:
                    self.token_expire = exp
                    self._save_state()
                return self.token
        # 2) direct refresh (works from IPs the auth server allows)
        try:
            return await self._refresh_token()
        except Exception as e:
            log.warning('direct token refresh failed: %s', e)
        # 3) externally-issued JWT (secret TODUS_JWT) if still valid
        env_jwt = os.environ.get('TODUS_JWT', '').strip()
        if env_jwt:
            exp = _jwt_exp(env_jwt)
            if exp - now > 600:
                self.token, self.token_expire = env_jwt, exp
                log.info('using externally provided TODUS_JWT '
                         '(valid for %.1fh)', (exp - now) / 3600)
                self._save_state()
                return env_jwt
            log.error('TODUS_JWT present but expired (exp=%s)', exp)
        raise RuntimeError(
            'no valid JWT: direct refresh failed (auth.todus.cu blocks this '
            'IP range?) and TODUS_JWT is missing/expired. Re-issue the JWT '
            'from an allowed host and update the repo secret.')

    async def _refresh_token(self) -> str:
        if not self.password:
            raise RuntimeError(f'no password for {self.number}; register first')
        auth = TodusAuth()
        loop = asyncio.get_event_loop()
        last_err = None
        for attempt in range(3):
            try:
                r = await loop.run_in_executor(
                    None, auth.token, self.number, self.password)
                self.token = r['token']
                self.token_expire = _jwt_exp(self.token) or (
                    r['expire'] or int(time.time() + 23 * 3600))
                log.info('token refreshed for %s (valid for %.1fh)', self.number,
                         (self.token_expire - time.time()) / 3600)
                self._save_state()
                return self.token
            except Exception as e:
                last_err = e
                log.warning('token refresh attempt %d failed: %s', attempt + 1, e)
                # auth.todus.cu blocks some IP ranges (e.g. GitHub runners);
                # on WARP-equipped hosts, rotate to a fresh egress IP and retry
                if await self._rotate_warp():
                    continue
                raise
        raise last_err

    async def _rotate_warp(self) -> bool:
        """Rotate the Cloudflare WARP identity for a fresh egress IP.

        Equivalent of `warp-cli registration delete && warp-cli registration
        new` for the wgcf-based setup (alphaxcv/warp action): the warp-rotate
        script drops the tunnel, deletes the registration, registers a new
        one and brings the tunnel back up. Breaks live connections (XMPP,
        Telegram) — callers should expect a reconnect right after.
        """
        import asyncio as _aio
        rotate_cmd = '/usr/local/bin/warp-rotate'
        if not os.path.exists(rotate_cmd):
            log.debug('no warp-rotate available (not a WARP host)')
            return False
        log.warning('rotating WARP identity for a fresh egress IP …')
        try:
            proc = await _aio.create_subprocess_exec(
                'sudo', rotate_cmd,
                stdout=_aio.subprocess.PIPE, stderr=_aio.subprocess.STDOUT)
            try:
                out, _ = await _aio.wait_for(proc.communicate(), 120)
            except _aio.TimeoutError:
                proc.kill()
                log.error('warp-rotate timed out')
                return False
            log.info('warp-rotate rc=%d out=%s', proc.returncode,
                     (out or b'').decode('utf-8', 'replace')[:200])
            return proc.returncode == 0
        except Exception:
            log.exception('warp-rotate failed to run')
            return False

    def _save_state(self):
        if self.state_path:
            json.dump({
                'number': self.number, 'passwd': self.password,
                'token': self.token, 'token_expire': self.token_expire,
            }, open(self.state_path, 'w'), indent=2)
            try:
                os.chmod(self.state_path, 0o600)
            except OSError:
                pass

    # ---------------- connection ----------------

    async def connect(self, on_message=None):
        self.on_message = on_message
        # clean up any previous connection
        if self.xmpp is not None:
            try:
                await self.xmpp.disconnect()
            except Exception:
                pass
        token = await self.ensure_token()
        if self.http is None:
            self.http = aiohttp.ClientSession()
        self.xmpp = ToDusXMPP(self.number, on_message=self._on_msg,
                              on_event=self._on_event,
                              resource_suffix=self.resource_suffix)
        try:
            await self.xmpp.connect(token)
        except Exception as e:
            # toDus JWTs appear single-session: a cached token can be
            # invalidated by any newer token request. Force a fresh one.
            log.warning('connect failed (%s); forcing token refresh', e)
            try:
                await self.xmpp.disconnect()
            except Exception:
                pass
            token = await self.ensure_token(force=True)
            self.xmpp = ToDusXMPP(self.number, on_message=self._on_msg,
                                  on_event=self._on_event,
                                  resource_suffix=self.resource_suffix)
            await self.xmpp.connect(token)

    async def _on_event(self, event, data):
        log.info('xmpp event: %s', event)
        if event == 'connected':
            # (re)join all my groups so live messages flow
            try:
                await self.join_all_groups()
            except Exception:
                log.exception('auto-join failed')

    async def join_all_groups(self):
        groups = await self.xmpp.my_groups()
        rooms = list(groups.keys())
        for room in rooms:
            if room not in self.xmpp.joined_rooms:
                await self.xmpp.join_room(room)
        log.info('presence in %d groups', len(rooms))
        return rooms

    async def _on_msg(self, msg: ToDusMessage):
        if self.on_message:
            await self.on_message(msg)

    async def run_forever(self, poll_interval=5):
        """Keep the connection alive, reconnecting on failures."""
        while True:
            try:
                if not self.xmpp or not self.xmpp.connected:
                    await self.connect(self.on_message)
                    await self.fetch_offline()
                await asyncio.sleep(poll_interval)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception('connection error; retrying in 10s')
                await asyncio.sleep(10)

    # ---------------- messaging ----------------

    async def send_group_text(self, room: str, text: str, reply_xml: str | None = None) -> str:
        return await self.xmpp.send_message(room, text, msg_type='gc',
                                            reply_xml=reply_xml)

    async def send_group_media(self, room: str, kind: str, data: bytes,
                               filename: str, caption: str,
                               reply_xml: str | None = None,
                               width=0, height=0, duration=0,
                               thumb: str | None = None,
                               hash_hex: str | None = None) -> str:
        """Upload a file to toDus S3 and send it in a group."""
        import hashlib
        if hash_hex is None:
            hash_hex = hashlib.sha256(data).hexdigest()
        ftype = {'image': 5, 'gif': 5, 'audio': 6, 'voice': 6,
                 'video': 7, 'file': 7}.get(kind, 7)
        put, get = await self.xmpp.get_upload_url(ftype, len(data), room)
        log.info('uploading %s (%d bytes) -> %s', filename, len(data),
                 put[:80])
        async with self.http.put(put, data=data, ssl=False) as r:
            if r.status not in (200, 201, 204):
                body = await r.text()
                raise RuntimeError(f'upload failed {r.status}: {body[:200]}')
        media = {'kind': kind, 'url': get, 'name': filename,
                 'size': len(data), 'hash': hash_hex,
                 'width': width, 'height': height, 'duration': duration,
                 'thumb': thumb}
        return await self.xmpp.send_message(
            room, caption if caption else None, msg_type='gc',
            media=media, reply_xml=reply_xml)

    async def download_media(self, msg: ToDusMessage) -> bytes:
        url = msg.media['url']
        # try fresh signed URL via gurl IQ
        try:
            fresh = await self.xmpp.get_download_url(url)
            if fresh:
                url = fresh
        except Exception as e:
            log.debug('gurl exchange failed (%s); using original url', e)
        async with self.http.get(url, ssl=False) as r:
            if r.status != 200:
                raise RuntimeError(f'download failed {r.status}')
            return await r.read()

    # ---------------- groups ----------------

    async def create_group(self, name: str, members: list[str]) -> str:
        jids = [f'{m}@{tx.DOMAIN}' for m in members]
        return await self.xmpp.create_group(name, jids)

    async def fetch_offline(self):
        await self.xmpp.fetch_offline()

    async def disconnect(self):
        if self.xmpp:
            await self.xmpp.disconnect()
        if self.http:
            await self.http.close()
