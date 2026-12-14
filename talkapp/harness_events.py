"""Durable, conversation-scoped messages from the paired Harness computer."""
import sqlite3
from contextlib import closing
from pathlib import Path

from . import lan_pairing as lan

KINDS = {'message': '电脑消息', 'completed': '任务完成', 'debug': '调试信息'}
MAX_PENDING = 256
PAGE = 6  # Even JSON-escaped control characters fit in one 160 KB response.


def _open(root):
    db = sqlite3.connect(Path(root) / 'outbox.db')
    db.execute('''CREATE TABLE IF NOT EXISTS events (
        id INTEGER PRIMARY KEY AUTOINCREMENT, peer TEXT NOT NULL, directory TEXT NOT NULL, scope TEXT NOT NULL,
        kind TEXT NOT NULL, text TEXT NOT NULL, created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)''')
    return closing(db)


def enqueue(root, directory, scope, kind, text):
    from .harness_lan import MANIFEST
    root = Path(root)
    if kind not in KINDS or not isinstance(text, str) or not text.strip() or len(text.encode('utf-8')) > 4000:
        raise ValueError('消息需为有效类型和 1–4000 UTF-8 字节的文字')
    peer = lan._load(root / 'lan-phone.json')
    config = lan._load(root / 'client-config.json') or {}
    if not peer or config.get('peer') != peer or config.get('manifest') != MANIFEST:
        raise ValueError('手机尚未完成 Harness 配对和配置')
    if not lan._hex(scope, 32):
        raise ValueError('需要明确指定手机会话 scope')
    state = lan._load(root / f'chat-{scope}.json') or {}
    if (state.get('directory') != str(Path(directory).resolve())
            or state.get('observed_peer') != peer['token_hash'] or 'observed' not in state):
        raise ValueError('找不到此工作目录下已同步的手机会话')
    with _open(root) as db, db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('DELETE FROM events WHERE peer<>?', (peer['token_hash'],))
        if db.execute('SELECT count(*) FROM events').fetchone()[0] >= MAX_PENDING:
            raise ValueError('待送达消息已满，请先在手机上接收')
        return db.execute('INSERT INTO events(peer,directory,scope,kind,text) VALUES (?,?,?,?,?)',
                          (peer['token_hash'], state['directory'], scope, kind, text.strip())).lastrowid


def collect(root, peer, directory, scope, after):
    if type(after) is not int or not 0 <= after < 2**63:
        raise ValueError('Invalid inbox cursor')
    with _open(root) as db, db:
        db.row_factory = sqlite3.Row
        db.execute('DELETE FROM events WHERE peer=? AND directory=? AND scope=? AND id<=?', (peer, directory, scope, after))
        return [dict(row) for row in db.execute('''SELECT id,kind,text,created FROM events
            WHERE peer=? AND directory=? AND scope=? ORDER BY id LIMIT ?''', (peer, directory, scope, PAGE))]


def phone_inbox(db, *, scope):
    db.execute('''CREATE TABLE IF NOT EXISTS harness_inbox (
        scope TEXT NOT NULL, id INTEGER NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL,
        created TEXT NOT NULL, PRIMARY KEY(scope,id))''')
    return db.execute('SELECT COALESCE(MAX(id),0) FROM harness_inbox WHERE scope=?', (scope,)).fetchone()[0]


def receive(db, scope, events):
    with db:
        after = phone_inbox(db, scope=scope)
        if not isinstance(events, list) or len(events) > PAGE:
            raise ValueError('Invalid inbox batch')
        rows = []
        for event in events:
            mid, kind, text, created = (event[key] for key in ('id', 'kind', 'text', 'created'))
            if (type(mid) is not int or not 0 < mid < 2**63 or kind not in KINDS or not isinstance(text, str)
                    or not 0 < len(text.encode('utf-8')) <= 4000 or not isinstance(created, str) or len(created) > 32):
                raise ValueError('Invalid inbox event')
            rows.append((scope, mid, kind, text, created))
        db.executemany('INSERT OR IGNORE INTO harness_inbox VALUES (?,?,?,?,?)', rows)
        return [row for row in rows if row[1] > after]


def recent(db, scope, limit=3):
    phone_inbox(db, scope=scope)
    return [tuple(row) for row in db.execute('''SELECT kind,text,created FROM harness_inbox
        WHERE scope=? ORDER BY id DESC LIMIT ?''', (scope, limit))]
