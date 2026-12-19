"""Harness pairing, LAN sync and OpenCode task routing for the chat view."""
import subprocess
import threading
import time
import hashlib
from pathlib import Path
from dataclasses import replace
from kivy.clock import Clock
from kivy.animation import Animation
from kivy.metrics import dp
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.popup import Popup
from kivy.utils import platform
import re
from . import theme


class HarnessMixin:
    def open_lan_pairing(self):
        from .pairing_view import open_pairing
        open_pairing(self)

    def open_opencode_direct(self):
        from .harness_view import open_harness
        open_harness(self)

    def pump_lan_opencode(self):
        from . import lan_opencode, opencode_tasks
        from .storage import data_dir
        import sqlite3
        root = data_dir()
        if self.closed or self.lan_opencode_busy:
            return
        remote = bool(self.lan_host and self.lan_host.sync_enabled and lan_opencode.enabled(root, False))
        rows = lan_opencode.pending(self.history.db, remote=remote)
        if not rows:
            return
        row = rows[0]
        mid = row['id']
        chat_id = row['chat_id']
        path = root / 'history.db'
        self.lan_opencode_busy = True

        def refresh(_):
            if not self.closed and not self.busy and not self.editing and self.chat_id == chat_id:
                self.render()

        def worker():
            status = ''
            try:
                if row['local'] or lan_opencode.enabled(root, False):
                    text = lan_opencode.claim(path, mid)
                    if text is not None:
                        if opencode_tasks.approval(text):
                            answer = '授权已过期或不再匹配，本次没有批准操作。'
                        elif row['execution']:
                            announced = {}

                            lan_opencode.progress_note(path, mid, '电脑已接单，正在启动 OpenCode。')
                            Clock.schedule_once(refresh)

                            def task_status(message):
                                self.notice(message)
                                if message.startswith('OpenCode 已接收任务'):
                                    lan_opencode.progress_note(path, mid, 'OpenCode 执行中，完成后会把结果发回这里。')
                                    Clock.schedule_once(refresh)

                            def authorize(code, request):
                                if code not in announced:
                                    import json
                                    action = json.dumps(request.get('action'), ensure_ascii=False)
                                    resources = json.dumps(request.get('resources'), ensure_ascii=False)
                                    if len(action) + len(resources) > 5000:
                                        return None  # Never request approval for truncated operations.
                                    announced[code] = lan_opencode.permission_note(path, mid, f'OpenCode 请求额外授权。\n\n操作：`{action}`\n\n资源（原文）：\n\n    '
                                                                 + resources + f'\n\n直接回复「好」或「拒绝」，也可说「批准本次 {code}」或「拒绝本次 {code}」。只适用这一次。')
                                    Clock.schedule_once(refresh)
                                return lan_opencode.take_approval(path, announced[code], code)

                            try:
                                answer = opencode_tasks.run(text, Path(__file__).resolve().parents[1],
                                    context=lan_opencode.context(path, mid), notice=task_status, authorize=authorize)
                            except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
                                answer = '未能启动 OpenCode 执行会话，请检查电脑上的 OpenCode V2 服务。'
                        else:
                            answer = lan_opencode.consult(text)
                        if lan_opencode.finish(path, mid, answer):
                            status = 'OpenCode 结果已写回原对话'
            except sqlite3.Error:
                status = '未能处理手机 OpenCode 请求，请检查同步状态'

            def done(_):
                self.lan_opencode_busy = False
                if status and not self.closed:
                    refresh(0)
                    self.notice(status)
            Clock.schedule_once(done)
        threading.Thread(target=worker, daemon=True).start()

    def open_mcp_bridge(self):
        enabled = self.mcp_bridge is not None
        self.action_sheet('OpenCode · 读取当前普通对话 / 回写笔记', [
            ('关闭本机桥接' if enabled else '允许 OpenCode 访问当前对话', self.toggle_mcp_bridge)])

    def toggle_mcp_bridge(self):
        if self.mcp_bridge:
            self.mcp_bridge.close()
            self.mcp_bridge = None
            return self.notice('OpenCode 本机桥接已关闭')
        from .mcp_bridge import Bridge, handle
        from .storage import data_dir
        def dispatch(request):
            import sqlite3
            bridge = self.mcp_bridge
            result, done = {}, threading.Event()
            def run(_):
                try:
                    if bridge is None or self.mcp_bridge is not bridge or done.is_set():
                        result['error'] = '本机桥接已关闭或等待超时'
                    else:
                        result['value'] = handle(self, request)
                except (ValueError, sqlite3.Error) as exc:
                    result['error'] = str(exc) if isinstance(exc, ValueError) else '数据库忙，请稍后重试'
                finally:
                    done.set()
            Clock.schedule_once(run)
            if not done.wait(4):
                done.set()
                return {'error': '电脑版未响应，请检查当前窗口'}
            return result
        try:
            self.mcp_bridge = Bridge(data_dir(), dispatch)
            self.notice('OpenCode 本机桥接已开启')
        except OSError:
            self.notice('无法开启 OpenCode 本机桥接')

    def start_lan_host(self, address):
        from .lan_pairing import PairingHost
        from .storage import data_dir
        if self.lan_host and self.lan_host.address != address:
            self.stop_lan_sync()
        if self.lan_host is None:
            self.lan_host = PairingHost(data_dir(), address)
        self.watch_lan_changes()
        return self.lan_host

    def enable_lan_host(self, address):
        host = self.start_lan_host(address)
        with host.lock:
            host.sync_enabled = True

    def restore_lan_auto_sync(self, _):
        from .lan_pairing import auto_sync
        from .storage import data_dir
        if self.closed:
            return
        value = auto_sync(data_dir(), platform == 'android')
        if value is True:
            self.start_lan_sync()
        elif value:
            try:
                self.enable_lan_host(value)
            except (OSError, ValueError):
                self.notice('无法自动开启局域网同步，请在「配对」检查电脑地址')

    def watch_lan_changes(self):
        if self.lan_refresh_event is not None:
            return
        def version():
            return self.history.db.execute('PRAGMA data_version').fetchone()[0]
        last_version = version()
        previous = None
        previous_progress = None
        def refresh(_):
            nonlocal last_version, previous, previous_progress
            if self.closed or self.busy or self.editing:
                return
            current_version = version()
            if previous is None or current_version != last_version or previous[0] != self.chat_id:
                signature = (self.chat_id, *self.history.db.execute('''SELECT active_leaf,
                    (SELECT count(*) FROM messages WHERE chat_id=chats.id) FROM chats WHERE id=?''', (self.chat_id,)).fetchone())
                current_progress = (self.history.goal(self.chat_id), self.history.steps(self.chat_id))
                if previous and previous[0] == signature[0] and previous != signature:
                    self.render()
                elif previous and previous[0] == signature[0] and previous_progress != current_progress:
                    self.refresh_progress()
                previous_progress = current_progress
                previous, last_version = signature, current_version
        refresh(0)
        self.lan_refresh_event = Clock.schedule_interval(refresh, 1)

    def start_lan_sync(self):
        from .lan_pairing import sync
        from .storage import data_dir
        if self.lan_sync_event is not None:
            return
        self.watch_lan_changes()
        root = data_dir()
        cancel = self.lan_sync_cancel = threading.Event()
        def tick(_):
            if self.closed or self.lan_sync_pending or self.busy:
                return
            self.lan_sync_pending = True
            def worker():
                import sqlite3
                try:
                    sync(root, cancel)
                    message = '局域网聊天同步已连接'
                except (OSError, ValueError, sqlite3.Error, KeyError, TypeError, RecursionError) as exc:
                    message = str(exc) if isinstance(exc, ValueError) else '同步暂不可用，将自动重试'
                def done(_):
                    self.lan_sync_pending = False
                    if not self.closed and not cancel.is_set() and not self.harness_connected and message != last_status[0]:
                        last_status[0] = message
                        self.show_status(message)
                Clock.schedule_once(done)
            threading.Thread(target=worker, daemon=True).start()
        last_status = [None]
        self.lan_sync_event = Clock.schedule_interval(tick, 3)
        tick(0)

    def stop_lan_sync(self):
        if self.lan_sync_cancel:
            self.lan_sync_cancel.set()
        for event in (self.lan_sync_event, self.lan_refresh_event):
            if event is not None:
                event.cancel()
        self.lan_sync_event = self.lan_refresh_event = None
        if self.lan_host:
            self.lan_host.close()
            self.lan_host = None

    def reply_harness_permission(self, text):
        from . import harness_lan
        cid = self.chat_id
        _, (root, scope), permission = self.harness_permissions.pop(cid)
        self.input.text = ''

        def worker():
            try:
                harness_lan.call(root, 'decision', scope=scope, request_id=permission['id'],
                                 decision='once' if text == '好' else 'reject')
                note = 'Harness 已收到本次授权答复。'
            except (OSError, ValueError, KeyError):
                note = '未确认 Harness 收到授权答复；未自动重发。'
            self.notice(note)

        threading.Thread(target=worker, daemon=True).start()

    @staticmethod
    def compact_command(text):
        return bool(re.fullmatch(r'(?:请|帮我|让\s*AI)?\s*(?:把|将)?\s*(?:压缩|折叠)(?:一下)?(?:当前|这段|本次)?(?:对话)?上下文[。！! ]*|(?:请|帮我)?\s*(?:把|将)\s*(?:当前|这段)?上下文(?:压缩|折叠)[。！! ]*', text.strip(), re.I))

    def retry_opencode(self, message_id):
        from . import lan_opencode
        from .storage import data_dir
        if self.busy or self.editing or self.lan_routing or self.pending_image or self.pending_files:
            return self.notice('请先结束当前操作并移除待发送附件')
        phone = platform == 'android' and self.lan_sync_event is not None and lan_opencode.enabled(data_dir(), True)
        desktop = platform == 'win'
        if not (phone or desktop) or self.history.is_temporary(self.chat_id):
            return self.notice('此处无法派单；手机请先开启同步和自动委派')
        row = next((row for row in lan_opencode.retry_choices(self.history.db, self.chat_id) if row['id'] == message_id), None)
        if row is None:
            return self.notice('任务已删除或仍在执行')
        self.history.append(self.chat_id, 'user', row['text'], parent=row['parent_id'],
                            lan_opencode=phone, local_opencode=desktop)
        if lan_opencode.retry_intent(self.input.text.strip()):
            self.input.text = ''
        self.render()
        self.notice('已用原始要求创建新任务，等待电脑接单')

    def route_lan_request(self, text, edit):
        from . import lan_opencode
        snapshot = (self.chat_id, self.editing, self.input.text, self.pending_image, tuple(self.pending_files))
        config = replace(self.config)
        self.lan_routing = True
        self.notice('正在判断是否交给工程助手…')

        def worker():
            try:
                answer = self.model_call(config, [('user', text, None)], lambda _: None, threading.Event(),
                                         task='engineering_route', prompt=lan_opencode.TASK_ROUTE_PROMPT, prepared=True)
                route = lan_opencode.should_delegate(answer)
            except Exception:
                route = False  # Classification failure goes to normal chat, never delegates.

            def done(_):
                self.lan_routing = False
                if not self.closed and snapshot == (self.chat_id, self.editing, self.input.text, self.pending_image, tuple(self.pending_files)):
                    self.send(edit, routed=route)
            Clock.schedule_once(done)
        threading.Thread(target=worker, daemon=True).start()

    def harness_target(self, chat_id):
        from . import chat_sync, harness_collaboration
        from .storage import data_dir
        if not self.android or self.history.is_temporary(chat_id):
            return None
        root = data_dir() / 'harness-phone'
        if (root / 'lan-computer.json').is_file():
            return root, harness_collaboration.scope(chat_sync.identity(self.history.db), chat_id)
        return None

    def set_harness_status(self, connected):
        if self.harness_indicator is None or self.harness_connected is connected:
            return
        self.harness_connected = connected
        indicator = self.harness_indicator
        Animation.cancel_all(indicator, 'color')
        if not connected:
            color = theme.TEXT_MUTED if connected is None else theme.DANGER
            indicator.color = color
            self.show_status('找不到 Harness' if connected is None else 'Harness 连接失败', color)
            return
        indicator.color = (.72, 1, .81, 1)
        self.show_status('连接成功', theme.LED_GREEN)
        Animation(color=theme.LED_GREEN, duration=.48, t='out_quad').start(indicator)

    def observe_harness(self, harness, revision, rows, *, probe=False):
        from . import harness_collaboration, harness_events, harness_lan
        snapshot = (harness, rows)
        unchanged = self.harness_observe_ack == snapshot
        if self.harness_observe_pending or (unchanged and not probe):
            return
        target_scope = harness[1]
        try:
            box_scope = self.harness_inbox_scope(harness) if target_scope else None
        except (OSError, ValueError, KeyError):
            self.set_harness_status(False)
            return
        after = harness_events.phone_inbox(self.history.db, scope=box_scope) if box_scope else 0
        self.harness_observe_pending = True
        inbox_ready = self.harness_inbox_ready

        def receive_other(scopes):
            from . import chat_sync
            replica = chat_sync.identity(self.history.db)
            wanted = set(scopes) - {target_scope}
            if not wanted:
                return
            for cid, in self.history.db.execute('SELECT id FROM chats WHERE temporary=0'):
                scope = harness_collaboration.scope(replica, cid)
                if scope not in wanted:
                    continue
                other = (harness[0], scope)
                try:
                    box = self.harness_inbox_scope(other)
                    if self.harness_inbox_scope(harness) != box_scope:
                        return
                    cursor = harness_events.phone_inbox(self.history.db, scope=box)
                except (OSError, ValueError, KeyError):
                    return
                self.harness_observe_pending = True

                def fetch():
                    batch = []
                    try:
                        batch = harness_lan.call(other[0], 'inbox', scope=scope, after=cursor)
                    except (OSError, ValueError, KeyError):
                        pass

                    def save(_):
                        self.harness_observe_pending = False
                        if self.closed or not batch:
                            return
                        try:
                            if self.harness_inbox_scope(other) != box:
                                return
                            added = harness_events.receive(self.history.db, box, batch)
                        except (OSError, ValueError, KeyError, TypeError):
                            return
                        if added and self.chat_id == cid:
                            self.harness_reports_dirty = True
                            if not self.busy:
                                self.render()
                        elif added and not self.busy:
                            self.notice('其他对话收到电脑回执')
                    Clock.schedule_once(save)
                threading.Thread(target=fetch, daemon=True).start()
                return  # One extra conversation per tick; next cursor acknowledges the batch.

        def sync():
            ok = False
            messages = []
            waiting = []
            try:
                inbox = harness_lan.configure(harness[0], inbox=True, pending_scopes=waiting)
                ok = (rows is None or (unchanged and inbox_ready == inbox)
                      or harness_collaboration.observe(*harness, revision, rows))
                if ok and inbox and target_scope:
                    messages = harness_lan.call(harness[0], 'inbox', scope=target_scope, after=after)
            except harness_lan.HostUnavailable:
                ok = None
            except (OSError, ValueError, KeyError):
                ok = False  # Offline sync never prevents a normal answer.

            def done(_):
                self.harness_observe_pending = False
                if not self.closed:
                    self.set_harness_status(ok)
                    self.harness_observe_ack = snapshot if ok else None
                    self.harness_inbox_ready = inbox if ok else False
                    if ok and inbox and target_scope and waiting:
                        receive_other(waiting)
                    if messages:
                        try:
                            if box_scope != self.harness_inbox_scope(harness):
                                return
                            added = harness_events.receive(self.history.db, box_scope, messages)
                        except (OSError, ValueError, KeyError, TypeError):
                            return
                        target = self.harness_target(self.chat_id)
                        if added and target and target[1] == target_scope:
                            self.harness_reports_dirty = True
                            if self.follow and not self.busy:
                                self.render()
                                self.bottom()
                            elif not self.busy:
                                self.notice('收到 Harness 工作回执')

            Clock.schedule_once(done)

        threading.Thread(target=sync, daemon=True).start()

    @staticmethod
    def harness_inbox_scope(target):
        from .lan_pairing import _computer
        root, scope = target
        _, _, fingerprint, secret = _computer(root)
        return hashlib.sha256(f'{fingerprint}:{secret}:{scope}'.encode()).hexdigest()

    def open_harness_inbox(self):
        from .harness_events import KINDS, phone_inbox
        from .widgets import button, field
        target = self.harness_target(self.chat_id)
        if not target:
            return self.notice('当前会话未连接 Harness 收件箱')
        try:
            scope = self.harness_inbox_scope(target)
        except (OSError, ValueError, KeyError):
            return self.notice('无法读取 Harness 配对信息')
        body = BoxLayout(orientation='vertical', padding=dp(8), spacing=dp(6))
        display = field('', readonly=True)
        body.add_widget(display)
        popup = Popup(title='Harness · 当前会话收件箱', content=body, size_hint=(.94, .84))

        def refresh(*_):
            if self.closed:
                return False
            phone_inbox(self.history.db, scope=scope)
            rows = self.history.db.execute('''SELECT kind,text,created FROM harness_inbox
                WHERE scope=? ORDER BY id DESC LIMIT 50''', (scope,))
            display.text = '\n\n'.join(f'{KINDS[kind]} · {created} UTC\n{text}' for kind, text, created in rows) or '尚未收到电脑消息。'

        body.add_widget(button('关闭', popup.dismiss, size_hint_y=None, height=dp(44)))
        refresh()
        event = Clock.schedule_interval(refresh, 2)
        popup.bind(on_dismiss=lambda *_: event.cancel())
        popup.open()

    def harness_reports(self, limit=3):
        from .harness_events import recent
        target = self.harness_target(self.chat_id)
        if not target:
            return []
        try:
            scope = self.harness_inbox_scope(target)
        except (OSError, ValueError, KeyError):
            return []
        return recent(self.history.db, scope, limit)

    def add_harness_report(self, kind, text, created):
        from .harness_events import KINDS
        from .legacy_widgets import surface
        from .widgets import message
        from .time_display import timestamp
        card = BoxLayout(orientation='vertical', padding=[dp(12), dp(6)], size_hint_y=None,
                         size_hint_x=.88, pos_hint={'center_x': .5})
        card.bind(minimum_height=card.setter('height'))
        from utils import fx
        surface(card, theme.PANEL)
        fx.surface(card, 'glass', theme.VFD_CYAN, cut=5)
        heading = message(f'Harness · {KINDS[kind]} · {timestamp(created)}')
        heading.color = theme.VFD_CYAN
        heading.font_size = dp(11)
        card.add_widget(heading)
        card.add_widget(message(text))
        self.messages.add_widget(card)

    def sync_current_harness(self, *_):
        if self.closed or self.harness_observe_pending:
            return
        harness = self.harness_target(self.chat_id)
        if not harness:
            # Temporary chats cannot sync, but the indicator still reflects the paired endpoint.
            if self.android and self.history.is_temporary(self.chat_id):
                from .storage import data_dir
                root = data_dir() / 'harness-phone'
                if (root / 'lan-computer.json').is_file():
                    return self.observe_harness((root, None), 0, None, probe=True)
            self.harness_observe_ack = None
            self.set_harness_status(None)
            return
        from .harness_collaboration import snapshot
        path = self.history.path(self.chat_id)
        self.observe_harness(harness, time.time_ns(), snapshot(path), probe=True)
