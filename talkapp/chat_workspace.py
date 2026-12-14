"""Settings, projects, library, memory and model panels opened from the chat view."""
from dataclasses import replace
from urllib.parse import urlparse
from kivy.core.clipboard import Clipboard
from kivy.metrics import dp
from kivy.utils import escape_markup
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.filechooser import FileChooserListView
from kivy.uix.popup import Popup
from kivy.uix.scrollview import ScrollView
from .client import image_list
from .backup import BackupConfig, restore
from .time_display import timestamp
from .speech import SpeechConfig
from .reading import select_passages
from .text_settings import ReadingConfig
from .collaboration import CollaborationConfig, identity
from .storage import Config, History
from . import theme
from .legacy_widgets import surface
from .widgets import POPUP_LARGE, button, divider, field, fit_popup, label, message


class WorkspaceMixin:
    def find_in_chat(self):
        body = BoxLayout(orientation='vertical', spacing=dp(6))
        query = field(hint_text='查找当前对话所有分支', multiline=False, size_hint_y=None, height=dp(44))
        body.add_widget(query)
        scroll = ScrollView()
        listing = BoxLayout(orientation='vertical', size_hint_y=None, spacing=dp(4))
        listing.bind(minimum_height=listing.setter('height'))
        popup = Popup(title='对话内查找', content=body, size_hint=(.94, .8))
        def search(*_):
            listing.clear_widgets()
            text = query.text.strip()
            if not text:
                return
            for node in self.history.db.execute('SELECT * FROM messages WHERE chat_id=? ORDER BY id', (self.chat_id,)):
                index = node['text'].lower().find(text.lower())
                if index < 0:
                    continue
                def jump(value=node['id']):
                    self.history.select(value)
                    self.render(focus_id=value)
                    popup.dismiss()
                caption = timestamp(node['created']) + ' · ' + node['text'][max(0, index - 15):index + 65].replace('\n', ' ')
                listing.add_widget(button(caption, jump, size_hint_y=None, height=dp(48)))
        query.bind(text=search)
        scroll.add_widget(listing)
        body.add_widget(scroll)
        body.add_widget(button('关闭', popup.dismiss, size_hint_y=None, height=dp(36)))
        popup.open()

    def prompt_library(self):
        import json
        from .storage import data_dir
        path = data_dir() / 'prompts.json'
        try:
            values = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            values = [{'title': '解释知识', 'text': '请用通俗语言和具体例子解释：'},
                      {'title': '分析方案', 'text': '请分析以下方案的优缺点、风险和执行步骤：'}]
        body = BoxLayout(orientation='vertical', spacing=dp(6))
        popup = Popup(title='常用提示词', content=body, size_hint=(.94, .8))
        scroll = ScrollView()
        listing = BoxLayout(orientation='vertical', size_hint_y=None, spacing=dp(4))
        listing.bind(minimum_height=listing.setter('height'))
        def populate():
            listing.clear_widgets()
            for item in values:
                row = BoxLayout(size_hint_y=None, height=dp(42), spacing=dp(4))
                row.add_widget(button(item['title'], lambda value=item: (self.fill_prompt(value['text']), popup.dismiss())))
                def remove(value=item):
                    values.remove(value)
                    save()
                    populate()
                row.add_widget(button('删除', remove, tone='danger', size_hint_x=None, width=dp(52)))
                listing.add_widget(row)
        def save():
            temporary = path.with_suffix('.tmp')
            temporary.write_text(json.dumps(values, ensure_ascii=False), encoding='utf-8')
            temporary.replace(path)
        scroll.add_widget(listing)
        body.add_widget(scroll)
        title = field(hint_text='新提示词名称', multiline=False, size_hint_y=None, height=dp(40))
        text = field(hint_text='提示词内容', size_hint_y=None, height=dp(90))
        body.add_widget(title)
        body.add_widget(text)
        def add():
            if title.text.strip() and text.text.strip():
                values.append({'title': title.text.strip()[:60], 'text': text.text.strip()[:6000]})
                save()
                populate()
                title.text = text.text = ''
        body.add_widget(button('保存提示词', add, size_hint_y=None, height=dp(38)))
        body.add_widget(button('关闭', popup.dismiss, size_hint_y=None, height=dp(36)))
        populate()
        popup.open()

    def model_label_touch(self, widget, touch):
        # Label spans the available toolbar width, but only its left-aligned
        # rendered name is interactive; blank toolbar space is not a target.
        text_width = min(widget.width, widget.caption.texture_size[0])
        if widget.collide_point(*touch.pos) and touch.x <= widget.x + text_width + dp(6):
            self.switch_model()
            return True

    def project_manager(self):
        if self.busy:
            return self.notice('请先停止当前回答再切换项目')
        body = BoxLayout(orientation='vertical', spacing=dp(6), padding=dp(8))
        current = self.history.project(self.chat_id)
        popup = Popup(title='项目 / ' + current['name'], content=body, size_hint=(.94, .8))
        name = field(hint_text='新项目名称', multiline=False, size_hint_y=None, height=dp(44))
        body.add_widget(name)
        def create():
            project_id = self.history.create_project(name.text or '新项目')
            self.history.move_chat(self.chat_id, project_id)
            self.render()
            popup.dismiss()
        body.add_widget(button('新建项目并移入当前对话', create, size_hint_y=None, height=dp(40)))
        scroll = ScrollView()
        listing = BoxLayout(orientation='vertical', size_hint_y=None, spacing=dp(4))
        listing.bind(minimum_height=listing.setter('height'))
        for project in self.history.projects():
            def move(value=project):
                self.history.move_chat(self.chat_id, value['id'])
                self.render()
                popup.dismiss()
            listing.add_widget(button(project['name'] + (' · 当前' if project['id'] == current['id'] else ''), move,
                                      size_hint_y=None, height=dp(40)))
        scroll.add_widget(listing)
        body.add_widget(scroll)
        body.add_widget(button('在当前项目新建对话', lambda: (popup.dismiss(), self.new_chat()), size_hint_y=None, height=dp(40)))
        body.add_widget(button('关闭', popup.dismiss, size_hint_y=None, height=dp(36)))
        popup.open()

    def library_view(self):
        body = BoxLayout(orientation='vertical', spacing=dp(6))
        popup = Popup(title='项目资料库', content=body, size_hint=(.94, .85))
        query = field(hint_text='输入关键词定位原文', multiline=False, size_hint_y=None, height=dp(42))
        body.add_widget(query)
        scroll = ScrollView()
        listing = BoxLayout(orientation='vertical', size_hint_y=None, spacing=dp(6))
        listing.bind(minimum_height=listing.setter('height'))
        for item in self.history.library(self.chat_id):
            listing.add_widget(button(f"{item['name']} · v{item['version']}",
                lambda value=item: self.view_saved_files([{'name': value['name'], 'content': select_passages(value['content'], query.text, 120000)}]),
                size_hint_y=None, height=dp(44)))
        scroll.add_widget(listing)
        body.add_widget(scroll)
        body.add_widget(button('从当前已选文件加入/更新资料库', lambda: self.save_pending_library(), size_hint_y=None, height=dp(42)))
        body.add_widget(button('关闭', popup.dismiss, size_hint_y=None, height=dp(36)))
        popup.open()

    def save_pending_library(self):
        try:
            for item in self.pending_files:
                self.history.save_library(self.chat_id, item['name'], item['content'])
            self.notice('已加入项目资料库' if self.pending_files else '请先从 + 选择文件')
        except ValueError as exc:
            self.notice(str(exc))

    def context_view(self):
        import json
        from .context import interactive_config
        body = BoxLayout(orientation='vertical', spacing=dp(6))
        row = self.history.db.execute('SELECT r.report FROM context_reports r JOIN messages m ON m.id=r.reply_id WHERE m.chat_id=? ORDER BY m.id DESC LIMIT 1', (self.chat_id,)).fetchone()
        report = json.loads(row[0]) if row else {'说明': '发送下一条消息后记录上下文组成；token为近似值'}
        text = '\n'.join(f'{key}: {value}' for key, value in report.items())
        effective = interactive_config(self.config)
        settings = (f'普通聊天预算：{effective.context_tokens:,} tokens\n'
                    f'常规输出预留：{effective.max_output_tokens:,} tokens（输入放不下时可下调）')
        body.add_widget(field(settings + '\n\n最近请求\n' + text, readonly=True))
        provider = self.config.api_base_url
        saved = self.history.db.execute('SELECT data FROM model_capabilities WHERE provider=? AND model=?', (provider, self.config.model)).fetchone()
        values = json.loads(saved[0]) if saved else {}
        for capability in ('tools', 'vision', 'audio', 'responses_api'):
            control = button('', lambda: None, size_hint_y=None, height=dp(36))
            def caption(widget=control, key=capability):
                widget.text = key + '：' + values.get(key, '未知')
            caption()
            def cycle(_, widget=control, key=capability):
                choices = ['未知', '支持（手动）', '不支持（手动）']
                current = values.get(key, '未知')
                values[key] = choices[(choices.index(current) + 1) % len(choices)] if current in choices else choices[0]
                widget.text = key + '：' + values[key]
                with self.history.db:
                    self.history.db.execute('INSERT OR REPLACE INTO model_capabilities VALUES (?,?,?)', (provider, self.config.model, json.dumps(values)))
            control.bind(on_release=cycle)
            body.add_widget(control)
        popup = Popup(title='上下文估算 / 模型能力档案', content=body, size_hint=(.94, .82))
        body.add_widget(button('上下文预算', self.show_summary, size_hint_y=None, height=dp(36)))
        body.add_widget(button('关闭', popup.dismiss, size_hint_y=None, height=dp(36)))
        popup.open()

    def export_chat(self):
        from .storage import data_dir
        from datetime import datetime
        parts = ['# TalkApp 对话\n']
        for node in self.history.path(self.chat_id):
            parts.append('## ' + ('你' if node['role'] == 'user' else node['model'] or 'AI') + '\n' + timestamp(node['created'], full=True))
            parts.append(node['text'])
            for item in self.history.files(node['id']):
                parts.append('附件：' + item['name'])
            if node['image']:
                parts.append(f"（{len(image_list(node['image']))}张图片，文本导出不包含图像）")
        text = '\n\n'.join(parts)
        def save():
            folder = data_dir() / 'exports'
            folder.mkdir(exist_ok=True)
            path = folder / (datetime.now().strftime('%Y%m%d-%H%M%S') + '.md')
            path.write_text(text, encoding='utf-8')
            self.notice('已导出至 ' + str(path))
        self.action_sheet('导出当前分支', [('复制 Markdown', lambda: Clipboard.copy(text)), ('保存 Markdown 文件', save)])

    def backup_settings(self):
        config = BackupConfig.load()
        body = BoxLayout(orientation='vertical', spacing=dp(6), padding=dp(8))
        popup = Popup(title='加密备份与恢复', content=body, size_hint=(.94, .9))
        scroll = ScrollView()
        form = BoxLayout(orientation='vertical', size_hint_y=None, spacing=dp(6))
        form.bind(minimum_height=form.setter('height'))
        enabled = button('', lambda: None, size_hint_y=None, height=dp(40))
        def toggle(*_):
            config.enabled = not config.enabled
            enabled.text = '定时加密备份：' + ('开' if config.enabled else '关')
        enabled.text = '定时加密备份：' + ('开' if config.enabled else '关')
        enabled.bind(on_release=toggle)
        form.add_widget(enabled)
        entries = {}
        for name, title in [('folder', '本地备份目录（空则应用私有目录）'), ('webdav_url', 'WebDAV HTTPS目录（可选）'),
                            ('username', 'WebDAV账号'), ('password', 'WebDAV密码'), ('passphrase', '备份加密口令（恢复必需）'),
                            ('interval_hours', '间隔小时'), ('keep', '本地保留份数')]:
            form.add_widget(label(title, size_hint_y=None, height=dp(24)))
            entries[name] = field(str(getattr(config, name)), multiline=False,
                                  password=name in ('password', 'passphrase'), size_hint_y=None, height=dp(42))
            form.add_widget(entries[name])
        scroll.add_widget(form)
        body.add_widget(scroll)
        status = label('运行/恢复前台时检查定时任务；恢复会覆盖历史和接口设置。请自行保管口令。', size_hint_y=None, height=dp(55))
        status.font_size = dp(11)
        body.add_widget(status)
        def save(now=False):
            try:
                value = BackupConfig(**{name: item.text.strip() for name, item in entries.items() if name not in ('interval_hours', 'keep')},
                    enabled=config.enabled, interval_hours=int(entries['interval_hours'].text), keep=int(entries['keep'].text))
                value.save()
                status.text = '已保存'
                if now:
                    self.backups.run(force=True)
            except (ValueError, OSError) as exc:
                status.text = str(exc)
        row = BoxLayout(size_hint_y=None, height=dp(40), spacing=dp(4))
        row.add_widget(button('保存', save))
        row.add_widget(button('立即备份', lambda: save(True)))
        row.add_widget(button('恢复文件', lambda: self.restore_picker(entries['passphrase'].text)))
        body.add_widget(row)
        body.add_widget(button('关闭', popup.dismiss, size_hint_y=None, height=dp(36)))
        popup.open()

    def restore_picker(self, passphrase):
        if self.busy:
            return self.notice('请先停止当前回答')
        if not passphrase:
            return self.notice('请先填写备份加密口令')
        if self.android:
            self.restore_password = passphrase
            return self.android.pick_backup()
        chooser = FileChooserListView(filters=['*.talkbackup'])
        body = BoxLayout(orientation='vertical')
        body.add_widget(chooser)
        popup = Popup(title='选择加密备份', content=body, size_hint=(.94, .85))
        body.add_widget(button('恢复', lambda: (self.confirm_restore(chooser.selection[0], passphrase), popup.dismiss()) if chooser.selection else None,
                               size_hint_y=None, height=dp(40)))
        popup.open()

    def confirm_restore(self, path, passphrase):
        from pathlib import Path
        payload = Path(path).read_bytes()
        self.action_sheet('恢复会覆盖现有历史和设置', [('确认恢复', lambda: self.restore_data(payload, passphrase))])

    def restore_data(self, payload, passphrase):
        if self.lan_host or self.lan_sync_event or self.lan_sync_pending:
            return self.notice('请先停止局域网同步，再恢复备份')
        if (self.busy or self.indexing or self.backups.lock.locked() or self.digest_inflight or self.history_summary_jobs
                or self.title_tasks or self.progress_jobs):
            return self.notice('当前有任务运行，请稍后再恢复')
        try:
            restore(payload, passphrase)
            self.history.close()
            self.history = History()
            self.history.recover_interrupted()
            self.config = Config.load()
            chats = self.history.chats()
            self.chat_id = chats[0][0] if chats else self.history.create()
            self.render()
            self.notice('恢复完成；外观设置下次启动生效')
        except Exception as exc:
            self.notice(str(exc) if isinstance(exc, ValueError) else '恢复失败，未识别备份内容')

    def temporary_chat(self):
        if self.busy:
            return self.notice('请先停止当前回答')
        self.leave_temporary()
        self.chat_id = self.history.create(temporary=True)
        self.clear_image()
        self.input.text = ''
        self.render()
        self.notice('临时对话：不读写长期记忆，退出后清除，不进入备份')

    def leave_temporary(self):
        if self.history.is_temporary(self.chat_id):
            self.history.delete(self.chat_id)

    def text_options(self):
        reading = ReadingConfig.load()
        body = BoxLayout(orientation='vertical', spacing=dp(6), padding=dp(8))
        popup = Popup(title='联网与后台任务', content=body, size_hint=(.94, .82))
        mode = button('', lambda: None, size_hint_y=None, height=dp(40))
        names = {'auto': '自动判断', 'on': '本次及后续强制搜索', 'off': '关闭联网'}
        def cycle(*_):
            modes = ['auto', 'on', 'off']
            reading.mode = modes[(modes.index(reading.mode) + 1) % 3]
            mode.text = '联网：' + names[reading.mode]
        mode.text = '联网：' + names.get(reading.mode, '自动判断')
        mode.bind(on_release=cycle)
        body.add_widget(mode)
        entries = {}
        for key, caption, value in [('search_key', 'Tavily 搜索密钥（可选）', reading.search_key),
                                     ('auxiliary_model', '后台模型ID（同一服务商，空则沿用主模型）', self.config.auxiliary_model),
                                    ('input_price', '输入单价 / 百万tokens（自行填写，统一币种）', str(self.config.input_price)),
                                    ('output_price', '输出单价 / 百万tokens', str(self.config.output_price))]:
            body.add_widget(label(caption, size_hint_y=None, height=dp(30)))
            entries[key] = field(value, multiline=False, password=key == 'search_key', size_hint_y=None, height=dp(44))
            body.add_widget(entries[key])
        status = label('默认免密钥搜索网页和图片。Tavily 可选，用于替换默认搜索服务。',
                       size_hint_y=None, height=dp(50))
        body.add_widget(status)
        def save():
            try:
                cfg = replace(self.config, auxiliary_model=entries['auxiliary_model'].text.strip(),
                              input_price=float(entries['input_price'].text), output_price=float(entries['output_price'].text))
                if min(cfg.input_price, cfg.output_price) < 0:
                    raise ValueError('单价不能为负数')
                cfg.save()
                reading.search_key = entries['search_key'].text.strip()
                reading.save()
                self.config = cfg
                popup.dismiss()
            except (ValueError, OSError) as exc:
                status.text = str(exc)
        body.add_widget(button('保存', save, size_hint_y=None, height=dp(40)))
        body.add_widget(button('关闭', popup.dismiss, size_hint_y=None, height=dp(36)))
        popup.open()

    def usage_view(self):
        usage = self.history.today_usage()
        text = f"{usage['tokens']:,} tokens"
        if usage['cost'] is not None:
            cost = f"{usage['cost']:.6f}".rstrip('0').rstrip('.')
            text += f'\n估算费用 {cost}'
        body = BoxLayout(orientation='vertical', spacing=dp(8), padding=dp(8))
        total = label(text)
        total.halign = 'center'
        body.add_widget(total)
        popup = Popup(title='今日累计用量', content=body, size_hint=(.88, None), height=dp(160))
        body.add_widget(button('关闭', popup.dismiss, size_hint_y=None, height=dp(40)))
        popup.open()

    def speech_settings(self):
        config = SpeechConfig.load()
        body = BoxLayout(orientation='vertical', spacing=dp(6), padding=dp(8))
        popup = Popup(title='语音与朗读', content=body, size_hint=(.94, .88))
        scroll = ScrollView()
        form = BoxLayout(orientation='vertical', size_hint_y=None, spacing=dp(6))
        form.bind(minimum_height=form.setter('height'))
        fields = {}
        for name, caption in [('endpoint', '电脑语音接口（留空用系统朗读）'), ('api_key', '语音服务密钥（可留空）'),
                              ('model', '语音模型'), ('voice', '音色 ID'), ('instruction', '语气描述（需服务端支持）'),
                              ('speed', '语速 0.5–2.0')]:
            form.add_widget(label(caption, size_hint_y=None, height=dp(24)))
            fields[name] = field(str(getattr(config, name)), password=name == 'api_key', multiline=False,
                                 size_hint_y=None, height=dp(42))
            form.add_widget(fields[name])
        auto = button('', lambda: None, size_hint_y=None, height=dp(38))
        fallback = button('', lambda: None, size_hint_y=None, height=dp(38))
        def captions():
            auto.text = '自动朗读回答：' + ('开' if config.auto_read else '关')
            fallback.text = '电脑不可用时系统兜底：' + ('开' if config.fallback else '关')
        def toggle(name):
            setattr(config, name, not getattr(config, name))
            captions()
        auto.bind(on_release=lambda *_: toggle('auto_read'))
        fallback.bind(on_release=lambda *_: toggle('fallback'))
        captions()
        form.add_widget(auto)
        form.add_widget(fallback)
        scroll.add_widget(form)
        body.add_widget(scroll)
        status = label('接口接收 JSON、返回 PCM WAV；语音服务独立于聊天模型。', size_hint_y=None, height=dp(42))
        status.font_size = dp(11)
        body.add_widget(status)
        def save(test=False):
            try:
                value = SpeechConfig(**{name: item.text.strip() for name, item in fields.items() if name != 'speed'},
                                     speed=float(fields['speed'].text), auto_read=config.auto_read, fallback=config.fallback)
                value.save()
                status.text = '已保存'
                if test:
                    self.speaker.speak('你好，我会用自然的语气陪你聊天。今天过得怎么样？')
            except (ValueError, OSError) as exc:
                status.text = str(exc)
        actions = BoxLayout(size_hint_y=None, height=dp(40), spacing=dp(6))
        actions.add_widget(button('保存', save))
        actions.add_widget(button('保存并试听', lambda: save(True)))
        actions.add_widget(button('停止', self.speaker.stop))
        body.add_widget(actions)
        body.add_widget(button('关闭', popup.dismiss, size_hint_y=None, height=dp(36)))
        popup.open()

    def memory_manager(self):
        body = BoxLayout(orientation='vertical', spacing=dp(6), padding=dp(8))
        popup = Popup(title='个人记忆与历史检索', content=body, size_hint=(.94, .86))
        toggle = button('', lambda: None, size_hint_y=None, height=dp(38))
        def switch():
            self.config = replace(self.config, memory_enabled=not self.config.memory_enabled)
            # This preference should also work before credentials are configured.
            from .storage import data_dir
            import json
            from dataclasses import asdict
            target = data_dir() / 'llm.json'
            temporary = target.with_suffix('.tmp')
            temporary.write_text(json.dumps(asdict(self.config), ensure_ascii=False), encoding='utf-8')
            temporary.replace(target)
            populate()
        toggle.bind(on_release=lambda *_: switch())
        body.add_widget(toggle)
        scroll = ScrollView()
        listing = BoxLayout(orientation='vertical', size_hint_y=None, spacing=dp(8))
        listing.bind(minimum_height=listing.setter('height'))
        scroll.add_widget(listing)
        body.add_widget(scroll)
        def populate():
            listing.clear_widgets()
            toggle.text = '记忆与历史检索：' + ('开启' if self.config.memory_enabled else '关闭')
            values = self.history.memories()
            automatic = self.history.long_memories(self.chat_id, budget=1000000, confirmed=False)
            for item in automatic:
                item['status'] = 'automatic'
            values.extend(automatic)
            visible = [value for value in values if value['status'] != 'rejected']
            if not visible:
                listing.add_widget(message('暂无记忆。开启后会从普通对话整理长期背景，也可主动添加。'))
            for item in visible:
                card = BoxLayout(orientation='vertical', size_hint_y=None, spacing=dp(4))
                card.bind(minimum_height=card.setter('height'))
                prefix = {'pending': '待确认', 'accepted': '已记住', 'automatic': item.get('layer', '自动整理')}[item['status']]
                text = label(prefix + ' · ' + item['text'], size_hint_y=None)
                text.bind(texture_size=lambda w, size: setattr(w, 'height', size[1] + dp(14)))
                card.add_widget(text)
                actions = BoxLayout(size_hint_y=None, height=dp(34), spacing=dp(4))
                if item['status'] == 'pending':
                    actions.add_widget(button('确认记住', lambda value=item: change(value, 'accepted')))
                actions.add_widget(button('编辑', lambda value=item: edit(value)))
                actions.add_widget(button('忽略' if item['status'] == 'pending' else '忘记', lambda value=item: change(value, 'rejected')))
                if item['source_id']:
                    actions.add_widget(button('来源', lambda value=item: self.open_memory_source(value, popup)))
                card.add_widget(actions)
                listing.add_widget(card)
        def change(item, status):
            if item['status'] == 'automatic':
                self.history.edit_long_memory(item['id'], None)
            else:
                self.history.update_memory(item['id'], status)
            populate()
        def edit(item=None):
            form = BoxLayout(orientation='vertical', spacing=dp(6))
            value = field(item['text'] if item else '', multiline=True)
            form.add_widget(value)
            editor = Popup(title='记忆内容（最多240字）', content=form, size_hint=(.9, .45))
            def save():
                if not value.text.strip() or len(value.text.strip()) > 240:
                    return self.notice('请填写1–240字的记忆')
                try:
                    if item and item['status'] == 'automatic':
                        self.history.edit_long_memory(item['id'], value.text)
                    elif item:
                        self.history.update_memory(item['id'], item['status'], value.text)
                    else:
                        with self.history.db:
                            self.history.db.execute("INSERT INTO memories(text,status) VALUES (?,'accepted')", (value.text.strip(),))
                except Exception:
                    return self.notice('这条记忆已存在，或保存失败')
                editor.dismiss()
                populate()
            form.add_widget(button('保存记忆', save, size_hint_y=None, height=dp(40)))
            form.add_widget(button('取消', editor.dismiss, size_hint_y=None, height=dp(36)))
            editor.open()
        body.add_widget(button('＋ 主动添加记忆', edit, size_hint_y=None, height=dp(40)))
        body.add_widget(button('关闭', popup.dismiss, size_hint_y=None, height=dp(36)))
        populate()
        popup.open()

    def open_memory_source(self, item, popup):
        node = self.history.node(item['source_id'])
        if not node:
            return self.notice('原对话已删除，记忆仍可单独管理')
        if self.busy:
            return self.notice('请先停止当前回答')
        self.chat_id = node['chat_id']
        self.history.select(node['id'])
        self.render()
        popup.dismiss()

    def show_recall(self, node):
        sources, memories = self.history.recall(node['id'])
        body = BoxLayout(orientation='vertical', spacing=dp(6))
        scroll = ScrollView()
        listing = BoxLayout(orientation='vertical', size_hint_y=None, spacing=dp(8))
        listing.bind(minimum_height=listing.setter('height'))
        popup = Popup(title='本次使用的背景 / 本地历史来源', content=body, size_hint=(.94, .8))
        if memories:
            text = label('已确认记忆：\n' + '\n'.join('- ' + value['text'] for value in memories), size_hint_y=None)
            text.bind(texture_size=lambda w, s: setattr(w, 'height', s[1] + dp(12)))
            listing.add_widget(text)
        for index, source in enumerate(sources, 1):
            text = label(f"[历史{index}] {source['title']} · {timestamp(source['created'], full=True)}\n{source['text']}", size_hint_y=None)
            text.bind(texture_size=lambda w, s: setattr(w, 'height', s[1] + dp(12)))
            listing.add_widget(text)
            listing.add_widget(button('打开原对话', lambda value=source: self.open_memory_source({'source_id': value['message_id']}, popup), size_hint_y=None, height=dp(36)))
        scroll.add_widget(listing)
        body.add_widget(scroll)
        body.add_widget(button('关闭', popup.dismiss, size_hint_y=None, height=dp(36)))
        popup.open()

    def fill_prompt(self, text):
        if not self.busy:
            self.input.text = text
            self.input.focus = True

    def switch_model(self):
        from utils import fx
        if self.busy:
            return self.notice('请先停止当前回答')
        from .role_button import RoleButton

        body = BoxLayout(orientation='vertical', spacing=dp(8), padding=dp(5))
        popup = Popup(title='切换模型', content=body, size_hint=POPUP_LARGE)
        collaboration = CollaborationConfig.load()
        active_key = identity(vars(self.config))
        editing = False
        header = BoxLayout(size_hint_y=None, height=dp(46), padding=(dp(8), 0), spacing=dp(6))
        surface(header, theme.DISPLAY_GLASS)
        fx.surface(header, 'glass', theme.VFD_CYAN, cut=5)
        count = label('')
        count.color = theme.VFD_CYAN
        header.add_widget(count)
        manage = button('管理', lambda: toggle_manage(), tone='ghost', size_hint_x=None, width=dp(70))
        header.add_widget(manage)
        body.add_widget(header)

        scroll = ScrollView(do_scroll_x=False, always_overscroll=False)
        items = BoxLayout(orientation='vertical', spacing=dp(8), size_hint_y=None)
        items.bind(minimum_height=items.setter('height'))
        listing = BoxLayout(orientation='vertical', spacing=dp(5), size_hint_y=None)
        listing.bind(minimum_height=listing.setter('height'))
        items.add_widget(listing)
        scroll.add_widget(items)
        body.add_widget(scroll)

        def save_roles(updated):
            nonlocal collaboration
            try:
                updated.save()
            except (ValueError, OSError):
                return self.notice('无法保存协作设置')
            collaboration = updated
            refresh_mode()

        def select(config):
            if self.busy:
                return self.notice('请先停止当前回答')
            config = replace(config, memory_enabled=self.config.memory_enabled)
            try:
                config.save()
            except ValueError as exc:
                return self.notice(str(exc))
            except OSError:
                return self.notice('无法保存模型设置')
            self.config = config
            self.notice(('协作主模型 / ' if collaboration.enabled else '当前模型 / ') + config.model + ' ▾')
            popup.dismiss()

        def confirm_delete(profile):
            key = identity(profile)
            host = urlparse(profile['api_base_url']).hostname or ''
            dialog = BoxLayout(orientation='vertical', spacing=dp(8), padding=dp(6))
            dialog.add_widget(message(f'{profile["model"]}\n{host}\n\n只移除此模型的本地配置，历史对话仍会保留。'))
            confirm = fit_popup(Popup(title='删除已保存模型？', content=dialog, auto_dismiss=False), dialog)

            def remove():
                try:
                    Config.delete_profile(profile['api_base_url'], profile['model'])
                except ValueError as exc:
                    confirm.dismiss()
                    return self.notice(str(exc))
                except OSError:
                    confirm.dismiss()
                    return self.notice('无法删除模型配置')
                confirm.dismiss()
                members = [value for value in collaboration.members if value != key]
                parser = '' if collaboration.audio_parser == key else collaboration.audio_parser
                if members != collaboration.members or parser != collaboration.audio_parser:
                    save_roles(replace(collaboration, members=members, audio_parser=parser,
                                       enabled=collaboration.enabled and bool(members)))
                refresh_rows()

            controls = BoxLayout(size_hint_y=None, height=dp(42), spacing=dp(8))
            controls.add_widget(button('取消', confirm.dismiss, tone='ghost'))
            controls.add_widget(button('确认删除', remove, tone='danger'))
            dialog.add_widget(controls)
            confirm.open()

        def refresh_rows():
            profiles = Config.profiles()
            count.text = f'已保存模型 · {len(profiles)}'
            listing.clear_widgets()
            if not profiles:
                listing.add_widget(message('还没有保存的模型。可在下方配置服务商。'))
            for profile in profiles:
                key = identity(profile)
                current = key == active_key
                host = urlparse(profile['api_base_url']).hostname or ''
                row = BoxLayout(size_hint_y=None, height=dp(60), spacing=dp(3), padding=(dp(6), dp(4)))
                surface(row, theme.DISPLAY_GLASS if current else theme.PANEL_RAISED)
                if current:
                    fx.surface(row, 'glass', theme.VFD_CYAN, cut=5)
                state = ('当前模型 · ' if current else '') + host
                title = (f'[b]{escape_markup(profile["model"])}[/b]\n'
                         f'[size={int(dp(11))}]{escape_markup(state)}[/size]')
                model = button(title, lambda value=profile: select(Config(**{
                    key: val for key, val in value.items() if key in Config.__dataclass_fields__})),
                    tone='ghost', markup=True, halign='left', valign='middle', shorten=True, shorten_from='right')
                model.bind(size=lambda widget, size: setattr(widget, 'text_size', (size[0], size[1])))
                model.color = theme.VFD_CYAN if current else theme.TEXT_PRIMARY
                row.add_widget(model)
                if editing:
                    row.add_widget(button('使用中' if current else '删除', lambda value=profile: confirm_delete(value),
                                          tone='ghost' if current else 'danger', disabled=current,
                                          size_hint_x=None, width=dp(64)))
                else:
                    member = key in collaboration.members
                    listening = key == collaboration.audio_parser
                    row.add_widget(button('讨论', lambda value=key: toggle_member(value),
                                          tone='primary' if member else 'ghost', size_hint_x=None, width=dp(46)))
                    role = 'both' if listening and member else 'ear' if listening else 'mouth'
                    parser_button = RoleButton(role=role)
                    parser_button.width = dp(52)
                    parser_button.bind(on_release=lambda widget, value=key: cycle_role(value, widget.role))
                    row.add_widget(parser_button)
                listing.add_widget(row)

        def toggle_manage():
            nonlocal editing
            editing = not editing
            manage.text = '完成' if editing else '管理'
            refresh_rows()

        def toggle_member(key):
            members = collaboration.members.copy()
            if key in members:
                members.remove(key)
            elif len(members) < 3:
                members.append(key)
            else:
                return self.notice('最多选择3个讨论成员')
            save_roles(replace(collaboration, members=members))
            refresh_rows()

        def cycle_role(key, role):
            next_role = {'mouth': 'ear', 'ear': 'both', 'both': 'mouth'}[role]
            members = [value for value in collaboration.members if value != key or next_role != 'ear']
            if next_role != 'ear' and key not in members:
                if len(members) >= 3:
                    return self.notice('最多选择3个讨论成员')
                members.append(key)
            parser = key if next_role != 'mouth' else ''
            save_roles(replace(collaboration, members=members, audio_parser=parser))
            refresh_rows()

        items.add_widget(divider())
        legend = message('点击名称切换主模型；「讨论」勾选会诊成员。右侧图标可设置听音频或参与讨论。')
        legend.color = theme.TEXT_SECONDARY
        legend.font_size = dp(11)
        items.add_widget(legend)
        mode = button('', lambda: save_roles(replace(collaboration, enabled=not collaboration.enabled)))
        review = button('', lambda: save_roles(replace(collaboration, review=not collaboration.review)))

        def refresh_mode():
            mode.text = '全量会诊' if collaboration.enabled else '单模型'
            review.text = '交叉评审：' + ('开' if collaboration.review else '关')

        modes = BoxLayout(size_hint_y=None, height=dp(42), spacing=dp(6))
        modes.add_widget(mode)
        modes.add_widget(review)
        items.add_widget(modes)
        custom = field(self.config.model, hint_text='当前服务商的模型 ID', multiline=False,
                       size_hint_y=None, height=dp(42))
        items.add_widget(custom)
        items.add_widget(button('使用手填模型', lambda: select(replace(self.config, model=custom.text.strip())),
                                size_hint_y=None, height=dp(42)))
        footer = BoxLayout(size_hint_y=None, height=dp(44), spacing=dp(8))
        footer.add_widget(button('配置服务商', lambda: (popup.dismiss(), self.settings())))
        footer.add_widget(button('关闭', popup.dismiss, tone='ghost'))
        body.add_widget(footer)
        refresh_mode()
        refresh_rows()
        popup.open()

    def refresh_summary_label(self):
        if self.summary_button is None:
            return  # The always-on summary row was removed; skip the per-render DB reads.
        path = self.history.path(self.chat_id)
        saved = self.history.summary(self.chat_id, path)
        limit = min(self.config.context_tokens, self.config.model_context_limit)
        self.summary_button.text = ('已有摘要' if saved else '完整上下文') + f' / 上限 {limit:,} tokens'

    def show_summary(self):
        body = BoxLayout(orientation='vertical', spacing=dp(8))
        path = self.history.path(self.chat_id)
        saved = self.history.summary(self.chat_id, path)
        text = saved['text'] if saved else '当前分支尚无摘要。接近预算时自动压缩较早内容，完整原文保留。\n\n预算为近似估算，建议低于服务商公布的模型上限。'
        body.add_widget(field(text, readonly=True, multiline=True))
        budget = field(str(self.config.context_tokens), multiline=False, size_hint_y=None, height=dp(44), hint_text='模型上下文预算 tokens')
        body.add_widget(label('应用上下文预算（默认 16,000）', size_hint_y=None, height=dp(26)))
        body.add_widget(budget)
        window = field(str(self.config.model_context_limit), multiline=False, size_hint_y=None, height=dp(42), hint_text='模型硬窗口上限')
        output = field(str(self.config.max_output_tokens), multiline=False, size_hint_y=None, height=dp(42), hint_text='输出预留tokens')
        body.add_widget(label('模型窗口上限', size_hint_y=None, height=dp(26)))
        body.add_widget(window)
        body.add_widget(label('输出预留（与输入共用预算）', size_hint_y=None, height=dp(26)))
        body.add_widget(output)
        popup = Popup(title='当前分支摘要 / 上下文预算', content=body, size_hint=(.94, .8))
        def save_budget():
            try:
                values = tuple(int(item.text) for item in (budget, window, output))
            except ValueError:
                return self.notice('预算、窗口和输出预留均需填写整数 tokens')
            try:
                config = replace(self.config, context_tokens=values[0], model_context_limit=values[1], max_output_tokens=values[2])
                config.save()
                self.config = config
                self.refresh_summary_label()
                popup.dismiss()
            except ValueError as exc:
                self.notice(str(exc))
            except OSError:
                self.notice('无法保存上下文设置，请检查可用存储空间')
        def rebuild():
            if self.busy:
                return self.notice('请先停止当前回答')
            self.history.clear_summaries(self.chat_id)
            self.refresh_summary_label()
            popup.dismiss()
            self.notice('摘要已清除，下次发送时按当前分支原文自动重建')
        body.add_widget(button('保存预算', save_budget, size_hint_y=None, height=dp(40)))
        body.add_widget(button('清除摘要 / 下次自动重建', rebuild, size_hint_y=None, height=dp(40)))
        body.add_widget(button('关闭', popup.dismiss, size_hint_y=None, height=dp(36)))
        popup.open()

    def settings(self):
        if self.busy:
            return self.notice("请先停止当前回答")
        from .legacy_settings import AISettingsPopup
        popup = AISettingsPopup()
        def refresh(*_):
            self.config = Config.load()
            self.show_status(self.config.model)
            self.status_dot.color = theme.VFD_CYAN if self.config.api_key else theme.TEXT_MUTED
            self.refresh_summary_label()
        popup.bind(on_dismiss=refresh)
        popup.open()
