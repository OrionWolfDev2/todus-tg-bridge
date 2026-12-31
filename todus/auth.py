"""toDus v2 authentication API (auth.todus.cu, protobuf over HTTPS)."""
from __future__ import annotations

import json
import logging
import uuid

import requests

from . import proto as pb

log = logging.getLogger('todus.auth')

AUTH_BASE = 'https://auth.todus.cu/'
USER_AGENT = 'ToDus 2.1.2 Auth'
CLIENT_VERSION = '30102'  # versionCode of toDus 2.1.2


class AuthError(Exception):
    pass


class TodusAuth:
    def __init__(self, base_url: str = AUTH_BASE, timeout: int = 20):
        self.base = base_url
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': USER_AGENT,
            'Content-Type': 'application/x-protobuf',
            'Accept': '*/*',
            'Accept-Encoding': 'gzip, deflate',
        })

    def _post(self, path: str, body: bytes, expect: str = 'proto'):
        url = self.base + path
        r = self.session.post(url, data=body, timeout=self.timeout)
        ct = r.headers.get('Content-Type', '')
        log.debug('POST %s -> %s %s (%d bytes, ct=%s)', path, r.status_code,
                  'OK' if r.ok else r.reason, len(r.content), ct)
        if not r.ok:
            # try to surface the error message
            try:
                txt = r.content.decode('utf-8', 'replace')
                if txt and txt[0] in '{[':
                    j = json.loads(txt)
                    raise AuthError(f'HTTP {r.status_code}: {j}')
            except (ValueError, KeyError):
                pass
            raise AuthError(f'HTTP {r.status_code}: {r.content[:300]!r}')
        return r.content, ct

    # ---- endpoints -----------------------------------------------------

    def reserve(self, username: str, client_token: str | None = None):
        """Request SMS code for `username` (phone number)."""
        client_token = client_token or str(uuid.uuid4())
        body = pb.pb_string(1, username) + pb.pb_string(2, client_token)
        data, ct = self._post('v2/auth/users.reserve', body)
        return data, ct

    def register(self, username: str, client_token: str, code: str):
        """Register with the SMS code. Server returns the account password."""
        body = (pb.pb_string(1, username) +
                pb.pb_string(2, client_token) +
                pb.pb_string(3, code))
        data, ct = self._post('v2/auth/users.register', body)
        try:
            fields = pb.pb_decode(data)
            passwd = pb.get_str(fields, 1)
            reserve = pb.get_msg(fields, 2)
            info = {}
            if reserve is not None:
                rf = pb.pb_decode(reserve)
                info = {
                    'username': pb.get_str(rf, 1),
                    'alias': pb.get_str(rf, 2),
                    'pictureUrl': pb.get_str(rf, 3),
                    'description': pb.get_str(rf, 4),
                    'version': pb.get_uint(rf, 5),
                    'todusId': pb.get_str(rf, 6),
                }
            return {'passwd': passwd, 'info': info}
        except Exception:
            return {'raw': data, 'ct': ct}

    def token(self, username: str, password: str,
              version: str = CLIENT_VERSION):
        """Get a JWT using username+password. No SMS needed."""
        body = (pb.pb_string(1, username) +
                pb.pb_string(2, password) +
                pb.pb_string(3, version))
        data, ct = self._post('v2/auth/token', body)
        fields = pb.pb_decode(data)
        success = pb.get_uint(fields, 1)
        token = pb.get_str(fields, 2)
        expire = pb.get_uint(fields, 3)
        if not token:
            raise AuthError(f'token failed: success={success} raw={data[:200]!r}')
        return {'success': success, 'token': token, 'expire': expire}

    def check(self, username: str, password: str):
        body = pb.pb_string(1, username) + pb.pb_string(2, password)
        data, ct = self._post('v2/auth/check', body)
        try:
            return pb.pb_decode(data)
        except Exception:
            return data
