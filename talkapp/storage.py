import json
import os
import sqlite3
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import urlparse
from datetime import datetime

from .output_modes import DEFAULT_MODE, MODES


# Follow the selected branch by id only: never fetch old base64 images for recall.
ACTIVE_PATH = '''WITH RECURSIVE active(chat_id,id) AS (
    SELECT id,active_leaf FROM chats WHERE temporary=0 AND active_leaf IS NOT NULL
    UNION SELECT a.chat_id,m.parent_id FROM active a JOIN messages m
    ON m.id=a.id AND m.chat_id=a.chat_id WHERE m.parent_id IS NOT NULL
) '''


def data_dir():
    if "ANDROID_ARGUMENT" in os.environ:
        from android.storage import app_storage_path
        root = Path(app_storage_path())
    else:
        root = Path(os.environ.get("TALKAPP_DATA_DIR", Path.home() / ".talkapp"))
    root.mkdir(parents=True, exist_ok=True)
    return root


@dataclass
class Config:
    api_key: str = ""
    api_base_url: str = "https://api.openai.com/v1"
    model: str = "gpt-4o-mini"
    system_prompt: str = "你是一个友好、可靠的日常聊天助手。默认用中文回答，按用户需要调整详细程度。"
    context_tokens: int = 16000
    model_context_limit: int = 272000
    max_output_tokens: int = 2048
    memory_enabled: bool = True
    auxiliary_model: str = ''
    input_price: float = 0.0
    output_price: float = 0.0

    @property
    def is_configured(self):
        return bool(self.api_key and self.api_base_url and self.model)

    @classmethod
    def load(cls):
        try:
            raw = json.loads((data_dir() / "llm.json").read_text(encoding="utf-8"))
            return cls(**{k: v for k, v in raw.items() if k in cls.__dataclass_fields__})
        except (OSError, ValueError, TypeError, AttributeError):
            return cls()

    def validate(self):
        url = urlparse(self.api_base_url)
        local = url.hostname in ('localhost', '127.0.0.1', '::1')
        if (url.scheme != "https" and not (url.scheme == 'http' and local)) or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError("API 地址必须使用 HTTPS（本机接口允许 HTTP），且不含账号和查询参数")
        if not self.api_key.strip() or not self.model.strip():
            raise ValueError("请填写 API Key 和模型名称")
        if not isinstance(self.context_tokens, int) or not 4000 <= self.context_tokens <= 1000000:
            raise ValueError('上下文预算需为 4000–1000000 tokens')
        if not isinstance(self.model_context_limit, int) or not 4000 <= self.model_context_limit <= 2000000:
            raise ValueError('模型窗口上限无效')
        if not isinstance(self.max_output_tokens, int) or not 256 <= self.max_output_tokens < min(self.context_tokens, self.model_context_limit):
            raise ValueError('输出预留至少256且必须小于上下文预算和模型窗口')

    def save(self):
        self.validate()
        path = data_dir() / "llm.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            tmp.chmod(0o600)
        except OSError:
            pass
        tmp.replace(path)
        profiles = self.profiles()
        identity = (self.api_base_url.rstrip('/'), self.model)
        profiles = [item for item in profiles if (item['api_base_url'].rstrip('/'), item['model']) != identity]
        profiles.insert(0, asdict(self))
        self._save_profiles(profiles)

    @staticmethod
    def _save_profiles(profiles):
        target = data_dir() / 'profiles.json'
        temporary = target.with_suffix('.tmp')
        temporary.write_text(json.dumps(profiles, ensure_ascii=False, indent=2), encoding='utf-8')
        try:
            temporary.chmod(0o600)
        except OSError:
            pass
        temporary.replace(target)

    @classmethod
    def delete_profile(cls, api_base_url, model):
        identity = (api_base_url.rstrip('/'), model)
        active = cls.load()
        if identity == (active.api_base_url.rstrip('/'), active.model):
            raise ValueError('请先切换到其他模型，再删除当前模型')
        profiles = cls.profiles()
        remaining = [item for item in profiles if (item['api_base_url'].rstrip('/'), item['model']) != identity]
        if len(remaining) == len(profiles):
            return False
        cls._save_profiles(remaining)
        return True

    @classmethod
    def profiles(cls):
        try:
            values = json.loads((data_dir() / 'profiles.json').read_text(encoding='utf-8'))
            return [value for value in values if isinstance(value, dict) and
                    all(key in value for key in ('api_base_url', 'model', 'api_key'))]
        except (OSError, ValueError, TypeError):
            return []


class History:
    @classmethod
    def reader(cls, path):
        """Independent connection for a chat worker; no migrations or writes."""
        reader = cls.__new__(cls)
        reader.db = sqlite3.connect(Path(path).as_uri() + '?mode=ro', uri=True, timeout=.5)
        reader.db.row_factory = sqlite3.Row
        return reader

    def __init__(self, path=None):
        self.db = sqlite3.connect(path or data_dir() / "history.db")
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS chats (
                id INTEGER PRIMARY KEY, title TEXT NOT NULL,
                updated TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY, chat_id INTEGER NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
                role TEXT NOT NULL, text TEXT NOT NULL, image TEXT,
                created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        """)
        self._migrate()

    def _migrate(self):
        additions = {
            'chats': {'active_leaf': 'INTEGER', 'pinned': 'INTEGER NOT NULL DEFAULT 0',
                      'manual_title': 'INTEGER NOT NULL DEFAULT 0', 'temporary': 'INTEGER NOT NULL DEFAULT 0',
                        'goal': "TEXT NOT NULL DEFAULT ''", 'project_id': 'INTEGER',
                        'output_mode': f'INTEGER NOT NULL DEFAULT {DEFAULT_MODE}'},
            'messages': {'parent_id': 'INTEGER', 'selected_child': 'INTEGER',
                         'state': "TEXT NOT NULL DEFAULT 'complete'", 'model': "TEXT NOT NULL DEFAULT ''",
                         'provider': "TEXT NOT NULL DEFAULT ''", 'error': "TEXT NOT NULL DEFAULT ''",
                         'diagram_source': 'TEXT'}}
        # Transactional migration: old linear history becomes the initial branch.
        with self.db:
            old = 'parent_id' not in {row[1] for row in self.db.execute('PRAGMA table_info(messages)')}
            for table, columns in additions.items():
                existing = {row[1] for row in self.db.execute(f'PRAGMA table_info({table})')}
                for name, declaration in columns.items():
                    if name not in existing:
                        self.db.execute(f'ALTER TABLE {table} ADD COLUMN {name} {declaration}')
            if old:
                for chat in self.db.execute('SELECT id FROM chats').fetchall():
                    parent = None
                    for node in self.db.execute('SELECT id FROM messages WHERE chat_id=? ORDER BY id', (chat[0],)).fetchall():
                        self.db.execute('UPDATE messages SET parent_id=? WHERE id=?', (parent, node[0]))
                        if parent:
                            self.db.execute('UPDATE messages SET selected_child=? WHERE id=?', (node[0], parent))
                        parent = node[0]
                    self.db.execute('UPDATE chats SET active_leaf=? WHERE id=?', (parent, chat[0]))
            self.db.execute('''CREATE TABLE IF NOT EXISTS summaries (
                id INTEGER PRIMARY KEY, chat_id INTEGER NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
                through_id INTEGER NOT NULL, text TEXT NOT NULL, model TEXT NOT NULL,
                created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)''')
            self.db.execute('CREATE INDEX IF NOT EXISTS message_parent ON messages(chat_id,parent_id)')
            self.db.executescript('''CREATE TABLE IF NOT EXISTS lan_replica (
                id INTEGER PRIMARY KEY CHECK(id=1), uuid TEXT NOT NULL);
                INSERT OR IGNORE INTO lan_replica VALUES(1,lower(hex(randomblob(16))));
                CREATE TABLE IF NOT EXISTS lan_chats (
                    uuid TEXT PRIMARY KEY, local_id INTEGER UNIQUE REFERENCES chats(id) ON DELETE SET NULL);
                CREATE TABLE IF NOT EXISTS lan_messages (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, uuid TEXT UNIQUE NOT NULL,
                    local_id INTEGER UNIQUE REFERENCES messages(id) ON DELETE SET NULL);
                CREATE TABLE IF NOT EXISTS lan_cursors (
                    peer TEXT PRIMARY KEY, received INTEGER NOT NULL DEFAULT 0);
                 CREATE TABLE IF NOT EXISTS lan_restore (
                     chat TEXT PRIMARY KEY, after_seq INTEGER NOT NULL DEFAULT 0);
                 CREATE TABLE IF NOT EXISTS lan_opencode (
                     message_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
                     state TEXT NOT NULL CHECK(state IN ('outgoing','pending','running','done')));
                 CREATE TABLE IF NOT EXISTS lan_opencode_auto_requests (
                     message_id INTEGER PRIMARY KEY REFERENCES lan_opencode(message_id) ON DELETE CASCADE);
                 CREATE TABLE IF NOT EXISTS opencode_local_tasks (
                     message_id INTEGER PRIMARY KEY REFERENCES lan_opencode(message_id) ON DELETE CASCADE);
                 CREATE TABLE IF NOT EXISTS opencode_execution_tasks (
                     message_id INTEGER PRIMARY KEY REFERENCES lan_opencode(message_id) ON DELETE CASCADE);
                 CREATE TABLE IF NOT EXISTS lan_progress (
                     chat TEXT PRIMARY KEY, registers TEXT NOT NULL, seen TEXT NOT NULL, hidden TEXT NOT NULL);
                 CREATE TABLE IF NOT EXISTS deleted_steps (
                     chat_id INTEGER REFERENCES chats(id) ON DELETE CASCADE, key TEXT NOT NULL,
                     PRIMARY KEY(chat_id,key));
                 CREATE TABLE IF NOT EXISTS step_folds (
                     chat_id INTEGER PRIMARY KEY REFERENCES chats(id) ON DELETE CASCADE,
                     summary TEXT NOT NULL, members TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS lan_progress_scan (
                    peer TEXT PRIMARY KEY, sent TEXT NOT NULL, received TEXT NOT NULL);''')
            self.db.executescript('''CREATE TABLE IF NOT EXISTS memories (
                id INTEGER PRIMARY KEY, text TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
                source_id INTEGER REFERENCES messages(id) ON DELETE SET NULL,
                created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(text));
                CREATE TABLE IF NOT EXISTS recall_sources (
                reply_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
                sources TEXT NOT NULL, memories TEXT NOT NULL);''')
            self.db.execute('''CREATE TABLE IF NOT EXISTS internal_digests (
                chat_id INTEGER NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
                chunk_key TEXT NOT NULL, text TEXT NOT NULL,
                PRIMARY KEY(chat_id,chunk_key))''')
            self.db.execute('''CREATE TABLE IF NOT EXISTS progress_notes (
                source_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
                title TEXT NOT NULL, text TEXT NOT NULL, PRIMARY KEY(source_id,title))''')
            self.db.executescript('''CREATE TABLE IF NOT EXISTS usage_log (
                id INTEGER PRIMARY KEY, task TEXT, model TEXT, provider TEXT,
                input_tokens INTEGER, output_tokens INTEGER, reported INTEGER, cost REAL,
                created TEXT DEFAULT CURRENT_TIMESTAMP);
                CREATE TABLE IF NOT EXISTS attachments (
                id INTEGER PRIMARY KEY, message_id INTEGER REFERENCES messages(id) ON DELETE CASCADE,
                name TEXT, content TEXT);
                CREATE TABLE IF NOT EXISTS web_sources (
                    reply_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE, content TEXT);''')
            if 'cached_input_tokens' not in {row[1] for row in self.db.execute('PRAGMA table_info(usage_log)')}:
                self.db.execute('ALTER TABLE usage_log ADD COLUMN cached_input_tokens INTEGER')
            self.db.execute('''CREATE TABLE IF NOT EXISTS progress_steps (
                id INTEGER PRIMARY KEY, chat_id INTEGER NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
                source_id INTEGER REFERENCES messages(id) ON DELETE CASCADE,
                title TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '', done INTEGER NOT NULL DEFAULT 0,
                active INTEGER NOT NULL DEFAULT 0, position INTEGER NOT NULL,
                created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)''')
            self.db.execute('''CREATE TABLE IF NOT EXISTS action_log (
                id INTEGER PRIMARY KEY, reply_id INTEGER REFERENCES messages(id) ON DELETE CASCADE,
                name TEXT NOT NULL, result TEXT NOT NULL, created TEXT DEFAULT CURRENT_TIMESTAMP)''')
            self.db.executescript('''CREATE TABLE IF NOT EXISTS projects (
                id INTEGER PRIMARY KEY, name TEXT NOT NULL, goal TEXT NOT NULL DEFAULT '');
                CREATE TABLE IF NOT EXISTS project_steps (
                id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                title TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '', done INTEGER DEFAULT 0,
                active INTEGER DEFAULT 0, position INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS library (
                id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                name TEXT NOT NULL, content TEXT NOT NULL, version INTEGER DEFAULT 1,
                updated TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(project_id,name));
                CREATE TABLE IF NOT EXISTS context_reports (
                reply_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE, report TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS model_capabilities (
                provider TEXT NOT NULL, model TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(provider,model));''')
            self.db.execute('''CREATE TABLE IF NOT EXISTS collaborations (
                reply_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE, content TEXT NOT NULL)''')
            self.db.execute('CREATE TABLE IF NOT EXISTS drafts (chat_id INTEGER PRIMARY KEY REFERENCES chats(id) ON DELETE CASCADE,text TEXT NOT NULL)')
            self.db.execute('''CREATE TABLE IF NOT EXISTS audio_parses (
                message_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
                text TEXT NOT NULL, parser TEXT NOT NULL)''')
            self.db.execute('''CREATE TABLE IF NOT EXISTS answer_reviews (
                id INTEGER PRIMARY KEY, message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
                model TEXT NOT NULL, provider TEXT NOT NULL, text TEXT NOT NULL,
                created TEXT DEFAULT CURRENT_TIMESTAMP)''')
            self.db.executescript('''CREATE TABLE IF NOT EXISTS memory_processed (
                message_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE, fingerprint TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS long_memory (
                id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
                category TEXT NOT NULL, semantic_key TEXT NOT NULL, text TEXT NOT NULL,
                operation TEXT NOT NULL, scope INTEGER NOT NULL DEFAULT 0,
                UNIQUE(source_id,category,semantic_key));''')

            columns = {row[1] for row in self.db.execute('PRAGMA table_info(action_log)')}
            for name, declaration in {'before_state': 'TEXT', 'after_state': 'TEXT', 'undone': 'INTEGER DEFAULT 0'}.items():
                if name not in columns:
                    self.db.execute(f'ALTER TABLE action_log ADD COLUMN {name} {declaration}')
            for chat in self.db.execute('SELECT * FROM chats WHERE project_id IS NULL').fetchall():
                project = self.db.execute('INSERT INTO projects(name,goal) VALUES (?,?)', (chat['title'], chat['goal'])).lastrowid
                self.db.execute('UPDATE chats SET project_id=? WHERE id=?', (project, chat['id']))
                for step in self.db.execute('SELECT * FROM progress_steps WHERE chat_id=? ORDER BY position', (chat['id'],)).fetchall():
                    self.db.execute('INSERT INTO project_steps(project_id,title,detail,done,active,position) VALUES (?,?,?,?,?,?)',
                                    (project, step['title'], step['detail'], step['done'], step['active'], step['position']))
            columns = {row[1] for row in self.db.execute('PRAGMA table_info(project_steps)')}
            if 'chat_id' not in columns:
                self.db.execute('ALTER TABLE project_steps ADD COLUMN chat_id INTEGER REFERENCES chats(id) ON DELETE CASCADE')
                for project in self.db.execute('SELECT id FROM projects').fetchall():
                    chats = self.db.execute('SELECT id,goal FROM chats WHERE project_id=? ORDER BY id', (project[0],)).fetchall()
                    if not chats:
                        continue
                    owner = chats[0]['id']
                    project_goal = self.db.execute('SELECT goal FROM projects WHERE id=?', (project[0],)).fetchone()[0]
                    if project_goal and not chats[0]['goal']:
                        self.db.execute('UPDATE chats SET goal=? WHERE id=?', (project_goal, owner))
                    for step in self.db.execute('SELECT id,title FROM project_steps WHERE project_id=?', (project[0],)).fetchall():
                        original = self.db.execute('''SELECT s.chat_id FROM progress_steps s JOIN chats c ON c.id=s.chat_id
                            WHERE c.project_id=? AND s.title=? ORDER BY s.id LIMIT 1''', (project[0], step['title'])).fetchone()
                        self.db.execute('UPDATE project_steps SET chat_id=? WHERE id=?', (original[0] if original else owner, step['id']))

    def save_draft(self, chat_id, text):
        if not self.db.execute('SELECT 1 FROM chats WHERE id=?', (chat_id,)).fetchone():
            return
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO drafts VALUES (?,?)', (chat_id, text))

    def draft(self, chat_id):
        row = self.db.execute('SELECT text FROM drafts WHERE chat_id=?', (chat_id,)).fetchone()
        return row[0] if row else ''

    def output_mode(self, chat_id):
        row = self.db.execute('SELECT output_mode FROM chats WHERE id=?', (chat_id,)).fetchone()
        mode = row[0] if row else DEFAULT_MODE
        return mode if type(mode) is int and 0 <= mode < len(MODES) else DEFAULT_MODE

    def set_output_mode(self, chat_id, mode):
        if type(mode) is not int or not 0 <= mode < len(MODES):
            raise ValueError('无效的输出模式')
        with self.db:
            self.db.execute('UPDATE chats SET output_mode=? WHERE id=?', (mode, chat_id))

    def memory_jobs(self, limit=None, *, source_id=None):
        import hashlib
        jobs = []
        rows = self.db.execute(ACTIVE_PATH + '''SELECT u.id,c.id,c.project_id,coalesce(t.text,u.text),p.fingerprint
            FROM active a JOIN messages r ON r.id=a.id AND r.chat_id=a.chat_id
            JOIN messages u ON u.id=r.parent_id AND u.chat_id=r.chat_id JOIN chats c ON c.id=u.chat_id
            LEFT JOIN audio_parses t ON t.message_id=u.id LEFT JOIN memory_processed p ON p.message_id=u.id
            WHERE r.role='assistant' AND r.state='complete' AND u.role='user' AND (? IS NULL OR u.id=?)
            ORDER BY u.id DESC''', (source_id, source_id))
        for mid, cid, project, text, done in rows:
            if not text.strip() or text == '（语音消息）':
                continue
            fingerprint = hashlib.sha256(text.encode()).hexdigest()
            if done != fingerprint:
                jobs.append(dict(source_id=mid, chat_id=cid, project_id=project, text=text, fingerprint=fingerprint))
                if limit and len(jobs) >= limit:
                    break
        return jobs

    def apply_memory(self, job, facts):
        # Recheck selected branch, deletion, completion and changed transcript.
        if self.memory_jobs(source_id=job['source_id']) != [job]:
            return False
        with self.db:
            self.db.execute('DELETE FROM long_memory WHERE source_id=?', (job['source_id'],))
            for fact in facts:
                self.db.execute('''INSERT OR REPLACE INTO long_memory(source_id,category,semantic_key,text,operation,scope)
                    VALUES (?,?,?,?,?,?)''', (job['source_id'], fact['category'], fact['key'], fact['text'], fact['operation'],
                                            job['project_id'] if fact['category'] == 'project' else 0))
            self.db.execute('INSERT OR REPLACE INTO memory_processed VALUES (?,?)', (job['source_id'], job['fingerprint']))
        return True

    def edit_long_memory(self, memory_id, text):
        with self.db:
            self.db.execute('UPDATE long_memory SET text=?,operation=? WHERE id=?',
                            (text.strip() if text else '', 'set' if text else 'forget', memory_id))

    def superseded_sources(self):
        """Avoid resurfacing an obsolete exchange through verbatim history search."""
        latest, blocked = set(), set()
        for row in self.db.execute(ACTIVE_PATH + '''SELECT l.* FROM long_memory l JOIN active a ON a.id=l.source_id
                ORDER BY l.source_id DESC,l.id DESC'''):
            key = (row['category'], row['semantic_key'], row['scope'])
            if key in latest or row['operation'] == 'forget':
                blocked.add(row['source_id'])
            latest.add(key)
        blocked.update(row[0] for row in self.db.execute("SELECT source_id FROM memories WHERE status='rejected' AND source_id IS NOT NULL"))
        return blocked

    def long_memories(self, chat_id, query='', budget=3500, *, confirmed=True):
        from .memory import terms
        if self.is_temporary(chat_id):
            return []
        project = self.project(chat_id)
        project_id = project['id'] if project else -1
        latest = {}
        for row in self.db.execute(ACTIVE_PATH + '''SELECT l.* FROM long_memory l JOIN active a ON a.id=l.source_id
                JOIN chats c ON c.id=a.chat_id WHERE l.scope=0 OR l.scope=c.project_id ORDER BY l.source_id,l.id'''):
            if row['scope'] and row['scope'] != project_id:
                continue
            latest[(row['category'], row['semantic_key'], row['scope'])] = dict(row)
        rejected = {item['text'] for item in self.memories('rejected')}
        values = [dict(item, key=item['semantic_key']) for item in latest.values()
                  if item['operation'] == 'set' and item['text'] not in rejected]
        if confirmed:
            values.extend(dict(item, category='confirmed', key='用户确认') for item in self.memories('accepted'))
        tokens = set(terms(query))
        def rank(item):
            hits = tokens & set(terms(item['key'] + ' ' + item['text']))
            return (bool(hits), len(hits), item['category'] in ('confirmed', 'user'), item['source_id'] or 0)
        values.sort(key=rank, reverse=True)
        selected, size, seen = [], 0, set()
        for item in values:
            normalized = ''.join(item['text'].lower().split())
            if normalized in seen or size + len(item['text']) + len(item['key']) > budget:
                continue
            selected.append(item)
            size += len(item['text']) + len(item['key'])
            seen.add(normalized)
        return selected

    def project(self, chat_id):
        row = self.db.execute('SELECT p.* FROM projects p JOIN chats c ON c.project_id=p.id WHERE c.id=?', (chat_id,)).fetchone()
        return dict(row) if row else None

    def projects(self):
        return [dict(row) for row in self.db.execute('SELECT * FROM projects ORDER BY id DESC')]

    def create_project(self, name):
        with self.db:
            return self.db.execute('INSERT INTO projects(name) VALUES (?)', (name.strip()[:100] or '新项目',)).lastrowid

    def move_chat(self, chat_id, project_id):
        if not self.db.execute('SELECT 1 FROM projects WHERE id=?', (project_id,)).fetchone():
            raise ValueError('项目不存在')
        with self.db:
            self.db.execute('UPDATE chats SET project_id=? WHERE id=?', (project_id, chat_id))

    def project_snapshot(self, chat_id):
        project = self.project(chat_id)
        chat = self.db.execute('SELECT title,manual_title FROM chats WHERE id=?', (chat_id,)).fetchone()
        fold = self.db.execute('SELECT summary,members FROM step_folds WHERE chat_id=?', (chat_id,)).fetchone()
        return {'project_id': project['id'], 'goal': self.goal(chat_id), 'steps': self.steps(chat_id),
                'deleted_steps': self.deleted_step_keys(chat_id), 'step_fold': list(fold) if fold else None,
                'title': chat['title'], 'manual_title': chat['manual_title']}

    def undo_action(self, action_id):
        row = self.db.execute('SELECT a.*,m.chat_id FROM action_log a JOIN messages m ON m.id=a.reply_id WHERE a.id=?', (action_id,)).fetchone()
        if not row or row['undone'] or not row['before_state']:
            raise ValueError('该操作不能撤销')
        before, after = json.loads(row['before_state']), json.loads(row['after_state'])
        current = self.project_snapshot(row['chat_id'])
        if 'deleted_steps' not in after:
            current.pop('deleted_steps')  # Older action records did not track local deletions.
        if 'step_fold' not in after:
            current.pop('step_fold')
        if current != after:
            raise ValueError('之后已有其他修改，为避免覆盖请让AI修改具体步骤')
        with self.db:
            self.db.execute('UPDATE chats SET goal=? WHERE id=?', (before['goal'], row['chat_id']))
            self.db.execute('DELETE FROM project_steps WHERE chat_id=?', (row['chat_id'],))
            for step in before['steps']:
                self.db.execute('''INSERT INTO project_steps(id,project_id,title,detail,done,active,position,chat_id)
                    VALUES (:id,:project_id,:title,:detail,:done,:active,:position,:chat_id)''',
                    {**step, 'chat_id': row['chat_id']})
            if 'deleted_steps' in before:
                self.db.execute('DELETE FROM deleted_steps WHERE chat_id=?', (row['chat_id'],))
                self.db.executemany('INSERT INTO deleted_steps VALUES (?,?)',
                                    [(row['chat_id'], key) for key in before['deleted_steps']])
            if 'step_fold' in before:
                self.db.execute('DELETE FROM step_folds WHERE chat_id=?', (row['chat_id'],))
                if before['step_fold']:
                    self._write_step_fold(row['chat_id'], *before['step_fold'])
            self.db.execute('UPDATE chats SET title=?,manual_title=? WHERE id=?', (before['title'], before['manual_title'], row['chat_id']))
            self.db.execute('UPDATE action_log SET undone=1 WHERE id=?', (action_id,))

    def library(self, chat_id):
        project = self.project(chat_id)
        return [dict(row) for row in self.db.execute('SELECT * FROM library WHERE project_id=? ORDER BY updated DESC,id DESC', (project['id'],))] if project else []

    def save_library(self, chat_id, name, content):
        if self.is_temporary(chat_id):
            raise ValueError('临时对话不能写入项目资料库')
        project = self.project(chat_id)
        with self.db:
            self.db.execute('''INSERT INTO library(project_id,name,content) VALUES (?,?,?)
                ON CONFLICT(project_id,name) DO UPDATE SET content=excluded.content,version=version+1,updated=CURRENT_TIMESTAMP''',
                (project['id'], name[:200], content[:120000]))

    def goal(self, chat_id):
        row = self.db.execute('SELECT goal FROM chats WHERE id=?', (chat_id,)).fetchone()
        return row[0] if row else ''

    def set_goal(self, chat_id, goal):
        with self.db:
            self.db.execute('UPDATE chats SET goal=? WHERE id=?', (goal, chat_id))

    def goals(self, chat_id):
        return [goal.strip() for goal in self.goal(chat_id).split('\n\n') if goal.strip()]

    def set_goals(self, chat_id, goals):
        if not isinstance(goals, list) or not all(isinstance(goal, str) and goal.strip() for goal in goals):
            raise ValueError('每条终极目标都需要填写文字')
        text = '\n\n'.join('\n'.join(line.strip() for line in goal.splitlines() if line.strip()) for goal in goals)
        if len(text) > 4000:
            raise ValueError('终极目标合计不能超过 4000 字')
        self.set_goal(chat_id, text)

    def steps(self, chat_id):
        return [dict(row) for row in self.db.execute('SELECT * FROM project_steps WHERE chat_id=? ORDER BY position,id', (chat_id,))]

    def save_progress_note(self, chat_id, leaf, title, text):
        if not isinstance(text, str) or not 0 < len(text.strip()) <= 300:
            raise ValueError('进度记录需为1–300字')
        if self.is_temporary(chat_id) or leaf is None:
            raise ValueError('只有普通对话才能保存进度记录')
        source = self.node(leaf)
        if not source or source['chat_id'] != chat_id:
            raise ValueError('找不到当前对话的记录来源')
        self.db.execute('INSERT OR REPLACE INTO progress_notes VALUES (?,?,?)', (leaf, title, text.strip()))

    def progress_notes(self, chat_id, query, *, leaf=None, limit=3, recent=False):
        from .memory import terms
        tokens = set(terms(query))
        if (not tokens and not recent) or self.is_temporary(chat_id):
            return []
        path = {node['id'] for node in self.path(chat_id, leaf)}
        matches = []
        for row in self.db.execute('''SELECT p.source_id,p.title,p.text FROM progress_notes p
            JOIN messages m ON m.id=p.source_id WHERE m.chat_id=? ORDER BY p.source_id DESC''', (chat_id,)):
            if row['source_id'] in path:
                score = len(tokens & set(terms(row['title'] + ' ' + row['text'])))
                if score or recent:
                    matches.append((score, dict(row)))
        if not recent:
            matches.sort(key=lambda item: item[0], reverse=True)
        return [row for _, row in matches[:limit]]

    def step_fold(self, chat_id):
        row = self.db.execute('SELECT summary,members FROM step_folds WHERE chat_id=?', (chat_id,)).fetchone()
        if not row:
            return '', set()
        saved = json.loads(row[1])
        current = [[s['id'], s['title'], s['detail']] for s in self.steps(chat_id) if s['done']]
        # If a member changes or is reopened, no longer show its old summary.
        if any(member not in current for member in saved):
            return '', set()
        return row[0], {member[0] for member in saved}

    def save_step_fold(self, chat_id, summary, members):
        current = [[s['id'], s['title'], s['detail']] for s in self.steps(chat_id) if s['done']]
        if len(members) < 2 or not summary.strip() or any(member not in current for member in members):
            return False
        with self.db:
            self._write_step_fold(chat_id, summary, json.dumps(members, ensure_ascii=False))
        return True

    def _write_step_fold(self, chat_id, summary, members_json):
        self.db.execute('INSERT OR REPLACE INTO step_folds VALUES (?,?,?)', (chat_id, summary, members_json))

    def merge_steps(self, chat_id, source_id, values):
        from .progress_sync import step_key
        if not self.node(source_id):
            return
        with self.db:
            existing = {item['title']: item for item in self.steps(chat_id)}
            deleted = {row[0] for row in self.db.execute('SELECT key FROM deleted_steps WHERE chat_id=?', (chat_id,))}
            position = max((item['position'] for item in existing.values()), default=-1) + 1
            for item in values:
                if item['title'] in existing or step_key(item['title']) in deleted:
                    continue
                self.db.execute('INSERT INTO project_steps(project_id,chat_id,title,detail,position) VALUES (?,?,?,?,?)',
                                (self.project(chat_id)['id'], chat_id, item['title'], item['detail'], position))
                existing[item['title']] = item
                position += 1

    def delete_step(self, chat_id, step_id):
        from .progress_sync import step_key
        with self.db:
            row = self.db.execute('SELECT title FROM project_steps WHERE chat_id=? AND id=?', (chat_id, step_id)).fetchone()
            if not row:
                return False
            self.db.execute('INSERT OR IGNORE INTO deleted_steps VALUES (?,?)', (chat_id, step_key(row[0])))
            self.db.execute('DELETE FROM project_steps WHERE chat_id=? AND id=?', (chat_id, step_id))
            return True

    def delete_steps(self, chat_id, ids):
        from .progress_sync import step_key
        if (not isinstance(ids, list) or not 1 <= len(ids) <= 24
                or any(type(item) is not int for item in ids) or len(set(ids)) != len(ids)):
            raise ValueError('请提供 1–24 个不同的实际步骤 ID')
        with self.db:
            self.db.execute('UPDATE project_steps SET position=position WHERE chat_id=? AND 0', (chat_id,))
            steps = {step['id']: step for step in self.steps(chat_id)}
            if not all(item in steps for item in ids):
                raise ValueError('部分步骤已不存在或不属于当前对话，未删除任何步骤；请重新查询进度')
            deleted = [{'id': item, 'title': steps[item]['title']} for item in ids]
            self.db.executemany('INSERT OR IGNORE INTO deleted_steps VALUES (?,?)',
                                [(chat_id, step_key(step['title'])) for step in deleted])
            self.db.executemany('DELETE FROM project_steps WHERE chat_id=? AND id=?',
                                [(chat_id, item) for item in ids])
        return deleted

    def deleted_step_keys(self, chat_id):
        return [row[0] for row in self.db.execute('SELECT key FROM deleted_steps WHERE chat_id=? ORDER BY key', (chat_id,))]

    def move_step(self, chat_id, step_id, number):
        self.move_steps(chat_id, [step_id], number)

    def move_steps(self, chat_id, ids, number):
        if (not isinstance(ids, list) or not 1 <= len(ids) <= 24
                or any(type(item) is not int for item in ids) or len(set(ids)) != len(ids)):
            raise ValueError('请提供 1–24 个不同的实际步骤 ID，不能用界面序号代替')
        with self.db:
            self.db.execute('UPDATE project_steps SET position=position WHERE chat_id=? AND 0', (chat_id,))
            steps = {step['id']: step for step in self.steps(chat_id)}
            if not set(ids) <= steps.keys():
                raise ValueError('找不到当前对话中的步骤 ID，请重新查询进度')
            remaining = [item for item in steps if item not in ids]
            if type(number) is not int or not 1 <= number <= len(remaining) + 1:
                raise ValueError(f'移动后第一项的目标序号应为 1–{len(remaining) + 1}')
            remaining[number - 1:number - 1] = ids
            self.db.executemany('UPDATE project_steps SET position=? WHERE id=? AND chat_id=?',
                                [(index, item, chat_id) for index, item in enumerate(remaining)])
            return [{'id': item, 'number': index, 'title': steps[item]['title']}
                    for index, item in enumerate(ids, number)]

    def reorder_steps(self, chat_id, ids, *, summary=None):
        with self.db:
            # Open the write transaction before reading the order and completion states.
            self.db.execute('UPDATE project_steps SET position=position WHERE chat_id=? AND 0', (chat_id,))
            steps = {step['id']: step for step in self.steps(chat_id)}
            if (not isinstance(ids, list) or not all(type(item) is int for item in ids)
                    or len(ids) != len(steps) or set(ids) != set(steps)):
                raise ValueError('排序需要当前对话全部步骤的 ID，每项恰好一次；请重新查询进度')
            members = []
            if summary is not None:
                members = [[i, steps[i]['title'], steps[i]['detail']] for i in ids if steps[i]['done']]
                if self.is_temporary(chat_id) or len(members) < 2:
                    raise ValueError('至少需要两项已完成步骤才能排序并折叠，顺序未更改')
            self.db.executemany('UPDATE project_steps SET position=? WHERE id=? AND chat_id=?',
                                [(position, item, chat_id) for position, item in enumerate(ids)])
            if summary is not None:
                self._write_step_fold(chat_id, summary, json.dumps(members, ensure_ascii=False))
        return len(members)

    def combine_steps(self, chat_id, ids, title):
        from .progress_sync import step_key
        steps = self.steps(chat_id)
        if not isinstance(ids, list) or not all(type(item) is int for item in ids) or len(set(ids)) < 2:
            raise ValueError('合并至少需要两个不同的步骤 ID')
        selected = [step for step in steps if step['id'] in ids]
        if len(selected) != len(ids):
            raise ValueError('合并步骤必须互不重复且都在当前对话中')
        key = step_key(title)
        if any(step_key(step['title']) == key for step in steps if step['id'] not in ids):
            raise ValueError('合并后的标题与其他步骤重复')
        first, *rest = selected
        detail = '\n\n'.join(f"{step['title']}\n{step['detail']}".strip() for step in selected)
        if len(detail) > 4000:
            raise ValueError('合并后的说明超过 4000 字，请分批合并')
        done = all(step['done'] for step in selected)
        active = not done and any(step['active'] for step in selected)
        with self.db:
            self.db.executemany('INSERT OR IGNORE INTO deleted_steps VALUES (?,?)',
                                [(chat_id, step_key(step['title'])) for step in selected if step_key(step['title']) != key])
            self.db.executemany('DELETE FROM project_steps WHERE chat_id=? AND id=?',
                                [(chat_id, step['id']) for step in rest])
            self.db.execute('UPDATE project_steps SET title=?,detail=?,done=?,active=? WHERE id=?',
                            (title, detail, int(done), int(active), first['id']))
            self.db.execute('DELETE FROM deleted_steps WHERE chat_id=? AND key=?', (chat_id, key))
        return first['id'], done

    def step_state(self, step_id, done=None, active=None):
        row = self.db.execute('SELECT chat_id FROM project_steps WHERE id=?', (step_id,)).fetchone()
        if not row:
            return
        with self.db:
            if done is not None:
                self.db.execute('UPDATE project_steps SET done=?,active=0 WHERE id=?', (int(done), step_id))
            if active is not None:
                self.db.execute('UPDATE project_steps SET active=0 WHERE chat_id=?', (row[0],))
                self.db.execute('UPDATE project_steps SET active=? WHERE id=?', (int(active), step_id))

    def usage(self, record):
        with self.db:
            self.db.execute('''INSERT INTO usage_log(task,model,provider,input_tokens,output_tokens,reported,cost,cached_input_tokens)
                VALUES (:task,:model,:provider,:input_tokens,:output_tokens,:reported,:cost,:cached_input_tokens)''',
                            {'cached_input_tokens': None, **record})

    def today_usage(self):
        return self.db.execute('''SELECT COALESCE(SUM(input_tokens), 0) + COALESCE(SUM(output_tokens), 0) AS tokens,
            SUM(cost) AS cost FROM usage_log WHERE date(created, 'localtime') = date('now', 'localtime')''').fetchone()

    def attach(self, message_id, files):
        with self.db:
            for item in files:
                self.db.execute('INSERT INTO attachments(message_id,name,content) VALUES (?,?,?)',
                                (message_id, item['name'], item['content']))

    def files(self, message_id):
        return [dict(row) for row in self.db.execute('SELECT name,content FROM attachments WHERE message_id=?', (message_id,))]

    def matching_message(self, chat_id, query):
        return next((dict(row) for row in self.db.execute('SELECT * FROM messages WHERE chat_id=? ORDER BY id DESC', (chat_id,))
                     if query.lower() in row['text'].lower()), None)

    def digest_work(self):
        from .memory import digest_chunks
        ready, pending = [], []
        for chat in self.search():
            for key, content in digest_chunks(self.path(chat['id'])):
                row = self.db.execute('SELECT text FROM internal_digests WHERE chat_id=? AND chunk_key=?',
                                      (chat['id'], key)).fetchone()
                item = {'chat_id': chat['id'], 'key': key, 'text': row[0] if row else content}
                (ready if row else pending).append(item)
        return ready, pending

    def save_digest(self, chat_id, key, text):
        from .memory import digest_chunks
        # A response arriving after deletion/edit must not restore stale history.
        if key not in {value[0] for value in digest_chunks(self.path(chat_id))}:
            return
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO internal_digests VALUES (?,?,?)', (chat_id, key, text))

    def memories(self, status=None):
        sql = 'SELECT * FROM memories' + (' WHERE status=?' if status else '') + ' ORDER BY id DESC'
        return [dict(row) for row in self.db.execute(sql, (status,) if status else ())]

    def propose_memory(self, text, source_id):
        if not self.node(source_id):
            return
        with self.db:
            self.db.execute('INSERT OR IGNORE INTO memories(text,source_id) VALUES (?,?)', (text.strip()[:240], source_id))

    def update_memory(self, memory_id, status, text=None):
        if status not in ('pending', 'accepted', 'rejected'):
            raise ValueError('Unknown memory status')
        with self.db:
            if text is not None:
                self.db.execute('UPDATE memories SET text=?,status=? WHERE id=?', (text.strip()[:240], status, memory_id))
            else:
                self.db.execute('UPDATE memories SET status=? WHERE id=?', (status, memory_id))

    def forget_memory(self, memory_id):
        # Keep a rejected tombstone so automatic extraction will not immediately re-add it.
        self.update_memory(memory_id, 'rejected')

    def save_recall(self, reply_id, sources, memories):
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO recall_sources VALUES (?,?,?)',
                            (reply_id, json.dumps(sources, ensure_ascii=False), json.dumps(memories, ensure_ascii=False)))

    def recall(self, reply_id):
        row = self.db.execute('SELECT sources,memories FROM recall_sources WHERE reply_id=?', (reply_id,)).fetchone()
        return (json.loads(row[0]), json.loads(row[1])) if row else ([], [])

    def recover_interrupted(self):
        with self.db:
            self.db.execute("UPDATE messages SET state='interrupted', error='应用关闭或中断，可重新生成' WHERE state='generating'")
            self.db.execute('DELETE FROM chats WHERE temporary=1')

    def create(self, temporary=False, project_id=None):
        with self.db:
            if project_id is None:
                project_id = self.create_project('临时项目' if temporary else '新项目')
            return self.db.execute("INSERT INTO chats(title,temporary,project_id) VALUES (?,?,?)", ('临时对话' if temporary else '新对话', int(temporary), project_id)).lastrowid

    def is_temporary(self, chat_id):
        row = self.db.execute('SELECT temporary FROM chats WHERE id=?', (chat_id,)).fetchone()
        return bool(row and row[0])

    def chats(self):
        return [tuple(row) for row in self.db.execute("SELECT id,title FROM chats ORDER BY pinned DESC,updated DESC,id DESC")]

    def search(self, query=''):
        pattern = '%' + query.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'
        return [dict(row) for row in self.db.execute('''SELECT c.* FROM chats c WHERE c.temporary=0 AND (
            c.title LIKE ? ESCAPE '\\' OR EXISTS (SELECT 1 FROM messages m WHERE m.chat_id=c.id
            AND m.text LIKE ? ESCAPE '\\')) ORDER BY c.pinned DESC,c.updated DESC,c.id DESC''', (pattern, pattern))]

    def node(self, message_id):
        row = self.db.execute('SELECT * FROM messages WHERE id=?', (message_id,)).fetchone()
        return dict(row) if row else None

    def path(self, chat_id, leaf=None):
        if leaf is None:
            row = self.db.execute('SELECT active_leaf FROM chats WHERE id=?', (chat_id,)).fetchone()
            leaf = row[0] if row else None
        result, seen = [], set()
        while leaf and leaf not in seen:
            seen.add(leaf)
            node = self.node(leaf)
            if not node or node['chat_id'] != chat_id:
                break
            result.append(node)
            leaf = node['parent_id']
        return list(reversed(result))

    def siblings(self, node):
        return [row[0] for row in self.db.execute('SELECT id FROM messages WHERE chat_id=? AND parent_id IS ? ORDER BY id',
                                                (node['chat_id'], node['parent_id']))]

    def select(self, message_id):
        node = self.node(message_id)
        if not node:
            return
        with self.db:
            for item in self.path(node['chat_id'], message_id):
                if item['parent_id']:
                    self.db.execute('UPDATE messages SET selected_child=? WHERE id=?', (item['id'], item['parent_id']))
            leaf = node
            seen = set()
            while leaf['selected_child'] and leaf['id'] not in seen:
                seen.add(leaf['id'])
                child = self.node(leaf['selected_child'])
                if not child or child['parent_id'] != leaf['id']:
                    break
                leaf = child
            self.db.execute('UPDATE chats SET active_leaf=? WHERE id=?', (leaf['id'], node['chat_id']))

    def messages(self, chat_id):
        return [(node['role'], node['text'], node['image']) for node in self.path(chat_id)]

    def append(self, chat_id, role, text, image=None, *, parent='active', state='complete', model='', provider='', lan_opencode=False,
               local_opencode=False):
        if parent == 'active':
            path = self.path(chat_id)
            parent = path[-1]['id'] if path else None
        if parent is not None:
            ancestor = self.node(parent)
            if not ancestor or ancestor['chat_id'] != chat_id:
                raise ValueError('消息不属于当前对话')
        with self.db:
            if lan_opencode or local_opencode:
                from .lan_opencode import valid_prompt
                if role != 'user' or state != 'complete' or image is not None or self.is_temporary(chat_id) or not valid_prompt(text):
                    raise ValueError('只能在普通对话中提交纯文字 OpenCode 请求')
            if role == "user" and not self.messages(chat_id):
                self.db.execute("UPDATE chats SET title=? WHERE id=?", ((text or "图片对话")[:24], chat_id))
            message_id = self.db.execute('''INSERT INTO messages(chat_id,role,text,image,parent_id,state,model,provider)
                VALUES (?,?,?,?,?,?,?,?)''', (chat_id, role, text, image, parent, state, model, provider)).lastrowid
            if lan_opencode or local_opencode:
                self.db.execute('INSERT INTO lan_opencode VALUES (?,?)', (message_id, 'pending' if local_opencode else 'outgoing'))
                self.db.execute('INSERT INTO lan_opencode_auto_requests VALUES (?)', (message_id,))
                self.db.execute('INSERT INTO opencode_execution_tasks VALUES (?)', (message_id,))
                if local_opencode:
                    self.db.execute('INSERT INTO opencode_local_tasks VALUES (?)', (message_id,))
            if parent:
                self.db.execute('UPDATE messages SET selected_child=? WHERE id=?', (message_id, parent))
            self.db.execute('UPDATE chats SET active_leaf=? WHERE id=?', (message_id, chat_id))
            self.db.execute("UPDATE chats SET updated=CURRENT_TIMESTAMP WHERE id=?", (chat_id,))
        return message_id

    def checkpoint(self, message_id, text, state='generating', error='', *, image=None, diagram_source=None):
        with self.db:
            self.db.execute('UPDATE messages SET text=?,state=?,error=? WHERE id=?', (text, state, error, message_id))
            if state == 'complete' and image:
                self.db.execute("UPDATE messages SET image=?,diagram_source=? WHERE id=? AND role='assistant'",
                                (image, diagram_source, message_id))
            if state != 'generating':
                self.db.execute('UPDATE chats SET updated=CURRENT_TIMESTAMP WHERE id=(SELECT chat_id FROM messages WHERE id=?)', (message_id,))

    def pin(self, chat_id):
        with self.db:
            self.db.execute('UPDATE chats SET pinned=1-pinned WHERE id=?', (chat_id,))

    def remove_branch(self, message_id):
        node = self.node(message_id)
        if not node:
            return
        with self.db:
            # Summaries may contain removed branch content; invalidate chat summaries.
            self.db.execute('DELETE FROM summaries WHERE chat_id=?', (node['chat_id'],))
            self.db.execute('''WITH RECURSIVE branch(id) AS (SELECT ? UNION ALL
                SELECT m.id FROM messages m JOIN branch b ON m.parent_id=b.id)
                DELETE FROM messages WHERE id IN (SELECT id FROM branch)''', (message_id,))
            siblings = self.siblings(node)
            replacement = siblings[-1] if siblings else node['parent_id']
            if node['parent_id']:
                self.db.execute('UPDATE messages SET selected_child=? WHERE id=?',
                                (siblings[-1] if siblings else None, node['parent_id']))
            self.db.execute('UPDATE chats SET active_leaf=? WHERE id=?', (replacement, node['chat_id']))
        if replacement:
            self.select(replacement)

    def save_summary(self, chat_id, through_id, text, model):
        with self.db:
            self.db.execute('INSERT INTO summaries(chat_id,through_id,text,model) VALUES (?,?,?,?)',
                            (chat_id, through_id, text, model))

    def summary(self, chat_id, path):
        ids = {node['id'] for node in path}
        for row in self.db.execute('SELECT * FROM summaries WHERE chat_id=? ORDER BY id DESC', (chat_id,)):
            if row['through_id'] in ids:
                return dict(row)

    def project_summaries(self, chat_id, *, limit=2, query=None):
        """Saved summaries from the selected branches of other chats in this project."""
        from .memory import terms
        keywords = set(terms(query or ''))
        if query is not None and not keywords:
            return []
        result = []
        rows = self.db.execute('''SELECT c.id,c.title FROM chats c
            WHERE c.project_id=(SELECT project_id FROM chats WHERE id=?) AND c.id<>? AND c.temporary=0
            AND EXISTS (SELECT 1 FROM summaries s WHERE s.chat_id=c.id)
            ORDER BY c.updated DESC,c.id DESC''', (chat_id, chat_id))
        for row in rows:
            summary = self.summary(row['id'], self.path(row['id']))
            if summary and summary['text'].strip():
                score = len(keywords & set(terms(row['title'] + ' ' + summary['text'])))
                if query is None or score >= 2:
                    result.append((score, {'title': row['title'], 'text': summary['text']}))
                if query is None and len(result) >= limit:
                    break
        result.sort(key=lambda item: item[0], reverse=True)
        return [item for _, item in result[:limit]]

    def clear_summaries(self, chat_id):
        with self.db:
            self.db.execute('DELETE FROM summaries WHERE chat_id=?', (chat_id,))

    def rename(self, chat_id, title):
        with self.db:
            self.db.execute("UPDATE chats SET title=?,manual_title=1 WHERE id=?", (title.strip()[:80] or "新对话", chat_id))

    def auto_title(self, chat_id, text):
        title = ' '.join(text.split()).strip('"“”')[:32]
        if title:
            with self.db:
                self.db.execute('UPDATE chats SET title=? WHERE id=? AND manual_title=0', (title, chat_id))

    def delete(self, chat_id):
        with self.db:
            # Legacy recall snapshots may contain quotations from deleted chats.
            self.db.execute('DELETE FROM recall_sources')
            self.db.execute("DELETE FROM chats WHERE id=?", (chat_id,))

    def close(self):
        self.db.close()
