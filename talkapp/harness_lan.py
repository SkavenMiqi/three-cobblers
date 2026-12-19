"""Paired, single-workspace OpenCode access without a desktop UI."""
import base64
import hashlib
import json
import re
import sqlite3
import threading
from pathlib import Path

from . import harness_events, lan_pairing as lan, opencode_tasks
from .harness_setup import VERSION, BUNDLE_ASSET

PORT = 47632
PREFIX = 'HARNESS1-'
MANIFEST = {'protocol': 1, 'client': 'TalkApp', 'features': ['observe_text', 'delegate', 'task_status', 'permission_reply']}


def session_info(request, directory, sid):
    if not isinstance(sid, str) or not re.fullmatch(r'ses[a-zA-Z0-9_-]+', sid):
        raise ValueError('未绑定电脑会话')
    info = request('get', '/api/session/' + sid)
    if (info.get('id') != sid or info.get('parentID') or info.get('time', {}).get('archived')
            or Path(info['location']['directory']).resolve() != Path(directory).resolve()):
        raise ValueError('电脑会话已归档或工程目录不匹配')
    return info


def bind_session(root, directory, sid, request):
    peer = (lan._load(root / 'lan-phone.json') or {}).get('token_hash')
    if not peer:
        raise ValueError('请先完成手机配对')
    info = session_info(request, directory, sid)
    lan._save(root / 'desktop-session.json', json.dumps({'directory': str(Path(directory).resolve()),
              'session': sid, 'peer': peer}).encode())
    return info


def model_label(model):
    if not model or not model.get('id'):
        return '未指定（跟随电脑默认设置）'
    return '/'.join(filter(None, [model.get('providerID'), model['id']])) + (
        ' · ' + model['variant'] if model.get('variant') else '')


def task_turn(rows):
    """Only follow synthetic continuations spawned by this exact phone turn."""
    children, parts = set(), []
    model = outcome = None
    for row in rows:
        kind = row['type']
        if kind == 'synthetic':
            meta = row.get('metadata') or {}
            if meta.get('source') != 'subagent' or meta.get('childID') not in children:
                return model, parts, outcome, True
            children.remove(meta['childID'])
            parts, outcome = [], None
        elif kind == 'user':
            return model, parts, outcome, True
        elif kind == 'idle':
            outcome = row.get('outcome')
            if not children or outcome != 'succeeded':
                break
            outcome = None
        elif kind == 'assistant':
            model = row.get('model') or model
            for part in row.get('content', []):
                if part.get('type') == 'tool' and part.get('name') == 'subagent':
                    meta = (part.get('state') or {}).get('metadata') or {}
                    if meta.get('status') == 'running' and meta.get('sessionID'):
                        children.add(meta['sessionID'])
                if part.get('type') == 'text' and part.get('text', '').strip():
                    parts.append(part['text'])
    return model, parts, outcome, False


class HarnessHost(lan.PairingHost):
    def __init__(self, root, address, directory, port=PORT, *, request=None):
        workspace = Path(directory).resolve(strict=True)
        if not workspace.is_dir():
            raise ValueError('Harness 工作目录必须是文件夹')
        self.directory = str(workspace)
        self.session_file = Path(root) / 'session.json'
        self.session_lock = threading.Lock()
        cli = opencode_tasks.executable() if request is None else None

        def request_opencode(method, route, body=None):
            reply = opencode_tasks.api(cli, method, route, body, timeout=8)
            if route.endswith('/reply'):
                return None
            if route == '/api/info':
                # OpenCode can return service metadata without the session API's envelope.
                return reply.get('data', reply)
            return reply['data']

        self.request = request or request_opencode
        super().__init__(root, address, port)
        self.sync_enabled = True

    def invitation(self):
        return PREFIX + super().invitation()[len(lan.PREFIX):]

    def _sync(self, connection, request):
        lan._write(connection, {'ok': True})
        args = lan._frame(connection, limit=512000)
        try:
            with self.session_lock:
                with self.lock:
                    if self.stop.is_set() or not self._respond(request).get('ok'):
                        return
                value = self.chat(args)
            lan._frame(connection, {'ok': True, 'data': value}, limit=160000)
        except (ValueError, OSError, KeyError, TypeError, sqlite3.Error, opencode_tasks.subprocess.SubprocessError):
            lan._frame(connection, {'ok': False}, limit=160000)

    def desktop_task(self, args, file, state, peer):
        op = args['action']
        empty = dict(lines=[], latest_user=None, finished=None, answer='', permission=None)
        binding = lan._load(self.root / 'desktop-session.json') or {}
        if binding.get('peer') != peer or binding.get('directory') != self.directory:
            return dict(empty, latest_user='unbound', answer='请在电脑目标会话中说「接管手机委派」。') if op == 'read' else False
        sid = binding['session']
        info = session_info(self.request, self.directory, sid)
        base = '/api/session/' + sid
        label = f"电脑会话：{info.get('title') or sid}\n会话设置：{model_label(info.get('model'))}"
        task = state.get('desktop_task') or {}
        if op == 'send':
            text, key = args.get('text'), args.get('id')
            if not isinstance(text, str) or not text.strip() or len(text.encode()) > 8000 or not lan._hex(key, 32):
                raise ValueError('Invalid task')
            submitted = state.setdefault('submitted', {})
            if key in submitted:
                return submitted[key] and task.get('key') == key and task.get('session') == sid
            mid = 'msg_' + key
            state.update(directory=self.directory, desktop_task=dict(session=sid, peer=peer, message=mid, key=key, auto_delivery=True))
            submitted[key] = False
            lan._save(file, json.dumps(state).encode())
            context = state.get('observed', []) if state.get('observed_peer') == peer else []
            harness_events.track(self.root, (peer, self.directory, args['scope'], sid, mid))
            queued = self.request('post', base + '/prompt', {'id': mid, 'delivery': 'queue',
                'text': opencode_tasks.prompt('【手机委派】' + text, context)})
            if queued.get('id') != mid:
                raise ValueError('Unexpected queued message')
            submitted[key] = True
            lan._save(file, json.dumps(state).encode())
            return True
        if task.get('session') != sid or task.get('peer') != peer:
            if op == 'decision':
                raise ValueError('授权会话已切换')
            return dict(empty, answer=label)
        mid = task['message']
        return self.task_result(args, sid, mid, label)

    def task_result(self, args, sid, mid, label):
        op = args['action']
        base = '/api/session/' + sid
        empty = dict(lines=[], latest_user=None, finished=None, answer='', permission=None)
        rows = self.request('get', base + '/message?limit=100&order=desc')
        index = next((i for i, row in enumerate(rows) if row.get('id') == mid and row['type'] == 'user'), None)
        if index is None:
            if op == 'decision':
                raise ValueError('未找到对应任务')
            queued = self.request('get', base + '/inbox')
            if any(row.get('id') == mid for row in queued):
                return dict(empty, latest_user=mid, answer=label + '\n等待电脑当前工作结束。')
            if len(rows) >= 100:
                rows = self.request('get', base + '/message?limit=1000&order=desc')
                index = next((i for i, row in enumerate(rows) if row.get('id') == mid and row['type'] == 'user'), None)
            if index is None:
                return dict(empty, answer=label + '\n未找到该任务的近期记录，请在电脑会话核对。')
        # Only expose this phone turn, never adjacent desktop messages or their permissions.
        model, parts, outcome, interrupted = task_turn(reversed(rows[:index]))
        if model:
            label += '\n实际回复模型：' + model_label(model)
        permissions = [] if outcome or interrupted else self.request('get', base + '/permission')
        permission = next((p for p in permissions if p.get('sessionID') == sid and p.get('id')), None)
        if op == 'decision':
            rid, decision = args.get('request_id'), args.get('decision')
            if (not permission or rid != permission['id'] or not re.fullmatch(r'[a-zA-Z0-9_-]+', rid)
                    or decision not in ('once', 'reject')):
                raise ValueError('Permission no longer pending')
            self.request('post', f'{base}/permission/{rid}/reply', {'decision': decision})
            return True
        result = {'succeeded': '已完成', 'failed': '执行失败', 'interrupted': '执行中断'}.get(outcome)
        if interrupted:
            result = '会话已收到新指令，请在电脑核对结果'
        text = '\n'.join(parts)
        if result and not text:
            text = '电脑未返回文字，请检查电脑会话中的执行状态。'
        return dict(empty, latest_user=mid, finished=result, answer=label + '\n\n' + (text if op == 'deliver' else text[-2000:]),
                    permission={'id': permission['id'], 'description': label + '\n' + json.dumps(
                        {k: permission[k] for k in ('permission', 'patterns', 'action', 'resource') if k in permission},
                        ensure_ascii=False)[:1200]} if permission else None)

    def deliver_pending(self):
        peer = (lan._load(self.peer_file) or {}).get('token_hash')
        if not peer:
            return
        for job in harness_events.pending(self.root, peer, self.directory):
            if self.stop.is_set():
                return
            sid, mid = job[-2:]
            try:
                info = session_info(self.request, self.directory, sid)
                label = f"电脑会话：{info.get('title') or sid}"
                state = self.task_result({'action': 'deliver'}, sid, mid, label)
                if state['finished']:
                    harness_events.complete(self.root, job, state['finished'] + '\n' + state['answer'])
                elif state['permission']:
                    harness_events.permission_notice(self.root, job, state['permission']['id'])
                elif not state['latest_user']:
                    harness_events.missing(self.root, job)
            except (ValueError, OSError, KeyError, TypeError, sqlite3.Error, opencode_tasks.subprocess.SubprocessError):
                continue  # Temporary OpenCode outage: never re-submit the prompt.

    def chat(self, args):
        if args.get('action') == 'configure':
            manifest = args.get('manifest')
            if not isinstance(manifest, dict) or type(manifest.get('protocol')) is not int or manifest != MANIFEST:
                return {'configured': False, 'protocol': MANIFEST['protocol']}
            file = self.session_file.with_name('client-config.json')
            settings = {'manifest': MANIFEST, 'peer': lan._load(self.peer_file), 'adapter': 'opencode-v2'}
            if lan._load(file) != settings:
                self.request('get', '/api/info')
                lan._save(file, json.dumps(settings).encode())
            result = {'configured': True, 'protocol': 1, 'features': MANIFEST['features']}
            offered = args.get('bundle_version')
            if type(offered) is int and VERSION < offered < 1000000:
                target = self.root / f'talkapp-harness-v{offered}.zip'
                if not target.is_file():
                    result['download_version'] = offered
                else:
                    result['available_version'] = offered
            if args.get('inbox') is True:
                result['inbox'] = True
                if args.get('pending_scopes') is True:
                    result['pending_scopes'] = harness_events.waiting_scopes(self.root, settings['peer']['token_hash'], self.directory)
            return result
        if args.get('action') == 'bundle_update':
            version = args.get('version')
            if type(version) is not int or not VERSION < version < 1000000:
                raise ValueError('Invalid bundle version')
            data = base64.b64decode(args['data'], validate=True)
            if not data.startswith(b'PK\x03\x04') or hashlib.sha256(data).hexdigest() != args.get('sha256'):
                raise ValueError('Invalid bundle digest')
            target = self.root / f'talkapp-harness-v{version}.zip'
            if not target.exists():
                lan._save(target, data)
                print(f'TalkApp Harness 新版已下载：{target}。关闭旧后台后用 Python 运行此文件并指定工程目录。', flush=True)
            return True
        scope = args.get('scope')
        if scope is not None and not lan._hex(scope, 32):
            raise ValueError('Invalid conversation scope')
        if scope:
            settings = lan._load(self.session_file.with_name('client-config.json'))
            if not isinstance(settings, dict) or settings.get('manifest') != MANIFEST or settings.get('peer') != lan._load(self.peer_file):
                raise ValueError('Client not configured')
        session_file = self.session_file if scope is None else self.session_file.with_name(f'chat-{scope}.json')
        state = lan._load(session_file)
        state = state if isinstance(state, dict) and state.get('directory') == self.directory else {}
        sid = state.get('session')
        if sid is not None and not re.fullmatch(r'ses[a-zA-Z0-9_-]+', sid):
            raise ValueError('Invalid stored session')
        op = args.get('action')
        if scope and op == 'inbox':
            from .harness_events import collect
            return collect(self.root, settings['peer']['token_hash'], self.directory, scope, args.get('after'))
        if scope and (op == 'observe' or (op == 'send' and 'rows' in args)):
            rows, revision = args.get('rows'), args.get('revision')
            if (type(revision) is not int or not 0 < revision < 2**63 or not isinstance(rows, list) or len(rows) > 20
                    or any(not isinstance(row, list) or len(row) != 2 or row[0] not in ('user', 'assistant')
                           or not isinstance(row[1], str) for row in rows)
                    or sum(len(row[1].encode('utf-8')) for row in rows) > 5600):
                raise ValueError('Invalid conversation snapshot')
            if state.get('observed_peer') != settings['peer']['token_hash'] or revision >= state.get('revision', 0):
                state.update(directory=self.directory, revision=revision, observed=rows,
                             observed_peer=settings['peer']['token_hash'])
                lan._save(session_file, json.dumps(state, ensure_ascii=False).encode('utf-8'))
            if op == 'observe':
                return True
        if scope and op in ('send', 'read', 'decision'):
            value = self.desktop_task(args, session_file, state, settings['peer']['token_hash'])
            if op == 'read' and value.get('latest_user') and value['latest_user'] != 'unbound':
                value['auto_delivery'] = bool((state.get('desktop_task') or {}).get('auto_delivery'))
            return value
        if op == 'send':
            text, key = args.get('text'), args.get('id')
            if not isinstance(text, str) or not text.strip() or len(text.encode('utf-8')) > 8000 or not lan._hex(key, 32):
                raise ValueError('Invalid message')
            if not sid:
                sid = self.request('post', '/api/session', {'title': 'TalkApp · 手机直连', 'agent': 'build',
                                    'location': {'directory': self.directory}})['id']
                if not isinstance(sid, str) or not re.fullmatch(r'ses[a-zA-Z0-9_-]+', sid):
                    raise ValueError('Invalid session')
                state.update(directory=self.directory, session=sid, submitted={})
            if key not in state['submitted']:
                state['submitted'][key] = False
                lan._save(session_file, json.dumps(state).encode())
                context = state.get('observed') or []
                message = opencode_tasks.prompt(text, context) if context else text
                queued = self.request('post', f'/api/session/{sid}/prompt', {'text': message})
                state['task_message'] = queued.get('id') if isinstance(queued, dict) else None
                state['submitted'][key] = True
                lan._save(session_file, json.dumps(state).encode())
            if not state['submitted'][key]:
                raise ValueError('Submission unknown')
            return True
        if op == 'decision' and sid:
            rid, decision = args.get('request_id'), args.get('decision')
            if not isinstance(rid, str) or not re.fullmatch(r'[a-zA-Z0-9_-]+', rid) or decision not in ('once', 'reject'):
                raise ValueError('Invalid permission decision')
            base = f'/api/session/{sid}/permission'
            if not any(item.get('id') == rid and item.get('sessionID') == sid for item in self.request('get', base)):
                raise ValueError('Permission no longer pending')
            self.request('post', f'{base}/{rid}/reply', {'decision': decision})
            return True
        if op != 'read':
            raise ValueError('Unsupported operation')
        if not sid:
            return {'lines': [], 'permission': None, 'latest_user': None, 'finished': None, 'answer': ''}
        base = f'/api/session/{sid}'
        rows = self.request('get', base + '/message?limit=20&order=desc')
        lines = []
        for row in reversed(rows[:20]):
            if row.get('type') == 'user':
                text = row.get('text') or ''
                who = '我'
            elif row.get('type') == 'assistant':
                text = '\n'.join(p['text'] for p in row.get('content', []) if p.get('type') == 'text')
                who = 'OpenCode'
            else:
                continue
            if text:
                lines.append([who, text[:1800]])
        permission = next((item for item in self.request('get', base + '/permission')
                           if item.get('sessionID') == sid and isinstance(item.get('id'), str)), None)
        latest_user = next((i for i, row in enumerate(rows) if row.get('type') == 'user'), None)
        if scope and latest_user is None:
            # Long builds can push the user's prompt beyond the 20 most recent tool messages.
            users = self.request('get', base + '/message?type=user&limit=1&order=desc')
            if users:
                latest_user = len(rows)
                rows.append(users[0])
        info = self.request('get', base) if args.get('scope') else {}
        outcome = info.get('outcome') if isinstance(info, dict) else None
        latest_id = rows[latest_user].get('id') if latest_user is not None else None
        if scope and state.get('task_message') and state['task_message'] != latest_id:
            # A queued prompt may not be visible yet. Never attribute the previous answer to it.
            return {'lines': [], 'latest_user': state['task_message'], 'finished': None, 'answer': '', 'permission': None}
        answer = '\n'.join(p['text'] for row in reversed(rows[:latest_user]) if row.get('type') == 'assistant'
                           for p in row.get('content', []) if p.get('type') == 'text') if latest_user is not None else ''
        return {'lines': lines, 'latest_user': latest_id,
                'finished': {'succeeded': '已完成', 'failed': '执行失败', 'interrupted': '执行中断'}.get(outcome), 'answer': answer[-2400:],
                'permission': {'id': permission['id'], 'description': json.dumps(
            {key: permission[key] for key in ('permission', 'patterns', 'action', 'resource', 'metadata') if key in permission},
            ensure_ascii=False)[:1200]} if permission else None}


def pair(root, code):
    if not code.startswith(PREFIX):
        raise ValueError('请扫描 Harness 后台专用二维码')
    lan.pair(root, lan.PREFIX + code[len(PREFIX):])


class HostUnavailable(ValueError):
    """The configured LAN endpoint could not be reached."""


def configure(root, *, inbox=False, updates=None, pending_scopes=None):
    try:
        result = call(root, 'configure', manifest=MANIFEST, bundle_version=VERSION, **({'inbox': True} if inbox else {}),
                      **({'pending_scopes': True} if pending_scopes is not None else {}))
    except OSError:
        raise HostUnavailable('找不到 Harness，请检查电脑后台和局域网。') from None
    except (ValueError, KeyError):
        raise ValueError('已保存配对，但未能配置 Harness；请检查电脑后台是否已更新并运行。') from None
    if isinstance(result, dict):
        if pending_scopes is not None:
            pending_scopes.extend(s for s in result.pop('pending_scopes', []) if lan._hex(s, 32))
        available = result.pop('available_version', None)
        if result.pop('download_version', None) == VERSION:
            try:
                data = Path(__file__).with_name(BUNDLE_ASSET).read_bytes()
                if call(root, 'bundle_update', version=VERSION, sha256=hashlib.sha256(data).hexdigest(),
                        data=base64.b64encode(data).decode('ascii')) is True:
                    available = VERSION
            except (OSError, ValueError, KeyError):
                pass  # Updating the desktop must not interrupt chat.
        if updates is not None and available == VERSION:
            updates.append(f'电脑已下载 v{VERSION}，请在电脑关闭旧后台后运行新版迷你包。')
    supported = isinstance(result, dict) and inbox and result.pop('inbox', False) is True
    if result != {'configured': True, 'protocol': 1, 'features': MANIFEST['features']}:
        raise ValueError('Harness 协作协议不兼容，请更新电脑后台。')
    return supported


def call(root, action, **payload):
    address, port, fingerprint, secret = lan._computer(root)
    with lan._connected(address, port, fingerprint) as secure:
        lan._write(secure, {'op': 'sync', 'secret': secret})
        if not lan._read(secure).get('ok'):
            raise ValueError('配对已解除，请重新扫码')
        lan._frame(secure, {'action': action, **payload}, limit=512000 if action == 'bundle_update' else 32000)
        reply = lan._frame(secure, limit=160000)
    if not reply.get('ok'):
        raise ValueError('未能确认 OpenCode 状态，未自动重发')
    return reply['data']
