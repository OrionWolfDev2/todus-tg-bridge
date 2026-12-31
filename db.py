"""SQLite persistence for the bridge (bridges, message id map, names)."""
from __future__ import annotations

import os
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS bridges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tg_chat_id INTEGER NOT NULL UNIQUE,
    todus_room TEXT NOT NULL UNIQUE,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS msg_map (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bridge_id INTEGER NOT NULL,
    tg_msg_id INTEGER NOT NULL,
    todus_msg_id TEXT NOT NULL,
    reply_xml TEXT,
    created_at INTEGER NOT NULL,
    UNIQUE(bridge_id, tg_msg_id),
    UNIQUE(bridge_id, todus_msg_id)
);
CREATE TABLE IF NOT EXISTS names (
    jid TEXT PRIMARY KEY,
    name TEXT
);
CREATE INDEX IF NOT EXISTS idx_msg_map_created ON msg_map(created_at);
"""


class BridgeDB:
    def __init__(self, path: str):
        os.makedirs(os.path.dirname(os.path.abspath(path)) or '.', exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.executescript(SCHEMA)
        self.conn.commit()
        self._prune()

    def _prune(self, max_age_days: int = 7):
        self.conn.execute(
            'DELETE FROM msg_map WHERE created_at < ?',
            (int(time.time()) - max_age_days * 86400,))
        self.conn.commit()

    # ---- bridges ----

    def link(self, tg_chat_id: int, todus_room: str) -> bool:
        try:
            self.conn.execute(
                'INSERT INTO bridges (tg_chat_id, todus_room, created_at) VALUES (?,?,?)',
                (tg_chat_id, todus_room, int(time.time())))
            self.conn.commit()
            return True
        except sqlite3.IntegrityError:
            return False

    def unlink(self, tg_chat_id: int = None, todus_room: str = None) -> bool:
        if tg_chat_id is None and todus_room is None:
            return False
        if tg_chat_id is not None:
            cur = self.conn.execute('DELETE FROM bridges WHERE tg_chat_id=?', (tg_chat_id,))
        else:
            cur = self.conn.execute('DELETE FROM bridges WHERE todus_room=?', (todus_room,))
        self.conn.commit()
        return cur.rowcount > 0

    def get_bridge(self, tg_chat_id: int = None, todus_room: str = None):
        if tg_chat_id is not None:
            cur = self.conn.execute(
                'SELECT id, tg_chat_id, todus_room FROM bridges WHERE tg_chat_id=?',
                (tg_chat_id,))
        else:
            cur = self.conn.execute(
                'SELECT id, tg_chat_id, todus_room FROM bridges WHERE todus_room=?',
                (todus_room,))
        row = cur.fetchone()
        return {'id': row[0], 'tg_chat_id': row[1], 'todus_room': row[2]} if row else None

    def all_bridges(self):
        cur = self.conn.execute('SELECT id, tg_chat_id, todus_room FROM bridges')
        return [{'id': r[0], 'tg_chat_id': r[1], 'todus_room': r[2]} for r in cur.fetchall()]

    # ---- message map ----

    def map_message(self, bridge_id: int, tg_msg_id: int, todus_msg_id: str,
                    reply_xml: str | None = None):
        try:
            self.conn.execute(
                'INSERT OR REPLACE INTO msg_map (bridge_id, tg_msg_id, todus_msg_id, reply_xml, created_at) '
                'VALUES (?,?,?,?,?)',
                (bridge_id, tg_msg_id, todus_msg_id, reply_xml, int(time.time())))
            self.conn.commit()
        except sqlite3.IntegrityError:
            pass

    def tg_to_todus(self, bridge_id: int, tg_msg_id: int):
        cur = self.conn.execute(
            'SELECT todus_msg_id, reply_xml FROM msg_map WHERE bridge_id=? AND tg_msg_id=?',
            (bridge_id, tg_msg_id))
        row = cur.fetchone()
        return {'todus_msg_id': row[0], 'reply_xml': row[1]} if row else None

    def todus_to_tg(self, bridge_id: int, todus_msg_id: str):
        cur = self.conn.execute(
            'SELECT tg_msg_id FROM msg_map WHERE bridge_id=? AND todus_msg_id=?',
            (bridge_id, todus_msg_id))
        row = cur.fetchone()
        return row[0] if row else None

    # ---- names ----

    def set_name(self, jid: str, name: str):
        self.conn.execute('INSERT OR REPLACE INTO names (jid, name) VALUES (?,?)',
                          (jid, name))
        self.conn.commit()

    def get_name(self, jid: str) -> str | None:
        cur = self.conn.execute('SELECT name FROM names WHERE jid=?', (jid,))
        row = cur.fetchone()
        return row[0] if row else None
