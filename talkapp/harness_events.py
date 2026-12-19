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
    db.execute('''CREATE TABLE IF NOT EXISTS deliveries (
        peer TEXT, directory TEXT, scope TEXT, session TEXT, message TEXT, misses INTEGER DEFAULT 0,
        PRIMARY KEY(peer,directory,scope,message))''')
    return closing(db)


def track(root, job):
    with _open(root) as db, db:
        db.execute('INSERT INTO deliveries(peer,directory,scope,session,message) VALUES (?,?,?,?,?)', job)


def pending(root, peer, directory):
    with _open(root) as db:
        return db.execute('SELECT peer,directory,scope,session,message FROM deliveries WHERE peer=? AND directory=?',
                          (peer, directory)).fetchall()


def waiting_scopes(root, peer, directory):
    with _open(root) as db:
        return [r[0] for r in db.execute('SELECT DISTINCT scope FROM events WHERE peer=? AND directory=? LIMIT 256',
                                         (peer, directory))]


def missing(root, job):
    with _open(root) as db, db:
        args = job[:3] + job[-1:]
        where = ' WHERE peer=? AND directory=? AND scope=? AND message=?'
        db.execute('UPDATE deliveries SET misses=misses+1' + where, args)
        row = db.execute('SELECT misses FROM deliveries' + where, args).fetchone()
        if row and row[0] == 10:
            db.execute('INSERT INTO events(peer,directory,scope,kind,text) VALUES (?,?,?,?,?)',
                       (*job[:3], 'debug', '暂未找到委派记录，仍会继续检查。请在电脑核对，不要重复派单。'))


def permission_notice(root, job, request_id):
    with _open(root) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS notified(message TEXT, request TEXT, PRIMARY KEY(message,request))')
        if db.execute('INSERT OR IGNORE INTO notified VALUES (?,?)', (job[-1], request_id)).rowcount:
            db.execute('INSERT INTO events(peer,directory,scope,kind,text) VALUES (?,?,?,?,?)',
                       (*job[:3], 'message', '电脑任务等待授权，请发送「电脑任务进度」查看并答复。'))


def complete(root, job, text):
    # A crash can leave either an outstanding job or the complete batch, never half a reply.
    with _open(root) as db, db:
        if not db.execute('DELETE FROM deliveries WHERE peer=? AND directory=? AND scope=? AND session=? AND message=?',
                          job).rowcount:
            return
        parts, start, size = [], 0, 0
        for index, char in enumerate(text):
            width = len(char.encode('utf-8'))
            if size + width > 3850:
                parts.append(text[start:index])
                start, size = index, 0
            size += width
        parts.append(text[start:])
        for i, part in enumerate(parts, 1):
            prefix = f'委派结果 {job[4][-6:]} · {i}/{len(parts)}\n' if len(parts) > 1 else ''
            db.execute('INSERT INTO events(peer,directory,scope,kind,text) VALUES (?,?,?,?,?)',
                       (*job[:3], 'completed', prefix + part))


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
