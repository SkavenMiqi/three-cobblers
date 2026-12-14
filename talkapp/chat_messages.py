"""Message list rendering, message actions, branches and conversation history."""
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from urllib.parse import urlparse
from weakref import ref
from kivy.clock import Clock, mainthread
from kivy.core.clipboard import Clipboard
from kivy.metrics import dp
from utils import fx
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.image import Image
from kivy.uix.popup import Popup
from kivy.uix.modalview import ModalView
from kivy.uix.scrollview import ScrollView
from . import diagram
from .client import image_list
from .markdown_view import MarkdownView, blocks as markdown_blocks
from .time_display import local_time, timestamp
from .collaboration import review_answer
import re
from .storage import Config
from . import theme
from .legacy_widgets import Bubble, surface
from utils.appearance import state as appearance
from .widgets import POPUP_FORM, POPUP_LARGE, EmptyState, button, field, fit_popup, label, message


_diagram_workers = ThreadPoolExecutor(max_workers=1, thread_name_prefix='chat-diagram')


class MessageListMixin:
    def bubble(self, role, text, image=None):
        box = Bubble("user" if role == "user" else "ai", text)
        for value in image_list(image):
            box.add_widget(self.image_preview(value), index=1)
            box.wide = True
        content = box.content
        self.messages.add_widget(box)
        self.bottom()
        return content

    def image_preview(self, value):
        import base64
        import io
        from kivy.core.image import Image as CoreImage

        texture = CoreImage(io.BytesIO(base64.b64decode(value.split(',', 1)[1])), ext='jpg').texture
        preview = Image(texture=texture, size_hint_y=None, height=dp(150))
        preview.bind(on_touch_down=lambda widget, touch: self.image_touch(widget, touch, value))
        return preview

    def assistant_content(self, node):
        text, source = node['text'], node['diagram_source']
        pictures = image_list(node['image'])
        if not source and not pictures and node['state'] == 'complete':
            candidate = diagram.unmarked_drawing(text, '')
            if candidate:
                parent = self.history.node(node['parent_id'])
                if not parent or not diagram.SOURCE_REQUEST.search(parent['text']):
                    text, source = candidate
        view = MarkdownView(text)
        if not source:
            return view, node['image']

        diagram_view = BoxLayout(orientation='vertical', size_hint_y=None)
        diagram_view.bind(minimum_height=diagram_view.setter('height'))
        view.add_widget(diagram_view)
        controls = BoxLayout(size_hint_y=None, height=dp(30), spacing=dp(4))
        view.add_widget(controls)
        source_view = None
        preview = self.image_preview(pictures[0]) if pictures else label('正在绘图…', size_hint_y=None, height=dp(24))
        showing_source = False
        failed = False

        def show(source_selected, result=None):
            nonlocal showing_source, source_view, preview, failed
            if result is not None:
                image, error = result
                failed = not image
                preview = (self.image_preview(image) if image else
                           label(error or '绘图失败', size_hint_y=None, height=dp(24)))
                source_selected = showing_source or failed
            showing_source = source_selected
            diagram_view.clear_widgets()
            if source_selected and source_view is None:
                source_view = MarkdownView()
                fenced = diagram.FENCED.fullmatch(source)
                code = fenced[1] if fenced else source
                source_view.add_raw(code, 'xml' if code.lstrip().startswith('<') else 'json')
            if source_selected and failed:
                diagram_view.add_widget(preview)
            diagram_view.add_widget(source_view if source_selected else preview)

        controls.add_widget(button('图', lambda: show(False)))
        controls.add_widget(button('源码', lambda: show(True)))
        show(False)
        if not pictures:
            target = ref(view)
            update = ref(show)

            def draw():
                if target() is None:
                    return
                result = diagram.render_result(source)

                def finish(_):
                    display, select = target(), update()
                    if (select and not self.closed and display is not None and display.parent is not None
                            and display.parent.parent is self.messages):
                        select(False, result)
                        self.bottom()

                Clock.schedule_once(finish)

            _diagram_workers.submit(draw)
        return view, pictures[1:] or None

    def image_touch(self, widget, touch, value):
        if widget.collide_point(*touch.pos) and not touch.is_mouse_scrolling:
            self.view_image(value)
            return True

    def view_image(self, value):
        import io
        import base64
        from kivy.core.image import Image as CoreImage
        from kivy.uix.scatter import Scatter
        texture = CoreImage(io.BytesIO(base64.b64decode(value.split(',', 1)[1])), ext='jpg').texture
        body = BoxLayout(orientation='vertical')
        scatter = Scatter(do_rotation=False)
        image = Image(texture=texture)
        scatter.bind(size=lambda w, size: setattr(image, 'size', size))
        scatter.add_widget(image)
        body.add_widget(scatter)
        popup = Popup(title='图片（双指或滚轮缩放）', content=body, size_hint=(.96, .92))
        body.add_widget(button('关闭', popup.dismiss, size_hint_y=None, height=dp(40)))
        popup.open()

    def bottom(self):
        if self.follow:
            self.bottom_event()

    def _scroll_bottom(self, _):
        if not self.closed and self.follow:
            self.scroll.scroll_y = 0

    def jump_bottom(self):
        self.follow = True
        rows = self.history.path(self.chat_id)
        if self.harness_reports_dirty or (rows and (not self.visible_message_ids or self.visible_message_ids[-1] != rows[-1]['id'])):
            self.render()
        self.bottom()

    def reading_scroll(self, widget, touch):
        if widget.collide_point(*touch.pos):
            self.follow = False
            Clock.schedule_once(lambda _: setattr(self, 'follow', self.scroll.scroll_y < .015), .4)

    def render(self, focus_id=None, page_start=None):
        self.refresh_output_mode()
        self.messages.clear_widgets()
        rows = self.history.path(self.chat_id)
        total = len(rows)
        start = max(0, total - self.MESSAGE_PAGE_SIZE) if page_start is None else max(0, min(page_start, total - 1))
        if focus_id is not None:
            index = next((i for i, row in enumerate(rows) if row['id'] == focus_id), None)
            if index is not None:
                start = max(0, index - self.MESSAGE_PAGE_SIZE // 2)
        end = min(total, start + self.MESSAGE_PAGE_SIZE)
        reports = []
        if self.android:
            self.harness_reports_dirty = end != total
            lower = rows[start]['created'] if start else None
            upper = rows[end]['created'] if end < total else None
            reports = [report for report in reversed(self.harness_reports(limit=50))
                       if (lower is None or report[2] >= lower) and (upper is None or report[2] < upper)]
            reports.sort(key=lambda report: report[2])
        report_index = 0
        rows = rows[start:end]
        self.visible_message_ids = [row['id'] for row in rows]
        if start:
            earlier = button('‹ 查看更早消息', lambda: self.message_page(max(0, start - self.MESSAGE_PAGE_SIZE)),
                             tone='ghost', size_hint_y=None, height=dp(40))
            earlier.color = theme.VFD_BLUE
            self.messages.add_widget(earlier)
        if not rows:
            self.messages.add_widget(EmptyState(self.shortcuts, self.config.is_configured))
        elif self.shortcuts.parent:
            self.shortcuts.parent.remove_widget(self.shortcuts)
        self.reply_label = None
        previous_day = None
        for node in rows:
            while report_index < len(reports) and reports[report_index][2] < node['created']:
                self.add_harness_report(*reports[report_index])
                report_index += 1
            moment = local_time(node['created'])
            day = moment.strftime('%Y-%m-%d') if moment else '时间未知'
            if day != previous_day:
                marker = label(day, size_hint_y=None, height=dp(26))
                marker.halign = 'center'
                marker.font_size = dp(11) * appearance.font_scale
                marker.color = theme.TEXT_MUTED
                self.messages.add_widget(marker)
                previous_day = day
            display, images = None, node['image']
            if node['role'] == 'assistant' and node['state'] != 'generating' and (node['text'] or node['diagram_source']):
                display, images = self.assistant_content(node)
            content = self.bubble(node['role'], node['text'] or ('正在思考…' if node['state'] == 'generating' else '（未返回文字）'), images)
            box = content.parent
            files = self.history.files(node['id'])
            if files:
                control = button('附件 · ' + ' / '.join(item['name'] for item in files),
                                 lambda values=files: self.view_saved_files(values), size_hint_y=None, height=dp(28))
                control.font_size = dp(11)
                control.shorten = True
                control.bind(size=lambda w, s: setattr(w, 'text_size', (max(1, s[0] - dp(8)), None)))
                box.add_widget(control)
                box.wide = True
                box.fit_width()
            if display is not None:
                box.remove_widget(content)
                box.add_widget(display)
            if node['state'] == 'generating':
                self.reply_label = content
                fx.reveal(box, dy=-6)
            self.add_actions(box, node)
            actions = self.history.db.execute('SELECT * FROM action_log WHERE reply_id=? ORDER BY id', (node['id'],)).fetchall()
            if actions:
                card = button(f"✓ 软件操作 {len(actions)} 项 · 查看", lambda value=node['id']: self.action_details(value),
                              size_hint_y=None, height=dp(28))
                card.font_size = dp(11)
                card.color = theme.VFD_CYAN
                box.add_widget(card)
            if focus_id == node['id']:
                self.follow = False
                Clock.schedule_once(lambda _, target=box: self.scroll.scroll_to(target, padding=dp(12), animate=False), .2)
        for report in reports[report_index:]:
            self.add_harness_report(*report)
        if end < total:
            later = button('查看后续消息 ›', lambda: self.message_page(end),
                           tone='ghost', size_hint_y=None, height=dp(40))
            later.color = theme.VFD_BLUE
            self.messages.add_widget(later)
        self.refresh_summary_label()
        self.refresh_progress()

    def message_page(self, start):
        self.follow = False
        self.render(page_start=start)
        Clock.schedule_once(lambda _: setattr(self.scroll, 'scroll_y', 1), .1)

    def action_details(self, reply_id):
        rows = self.history.db.execute('SELECT * FROM action_log WHERE reply_id=? ORDER BY id DESC', (reply_id,)).fetchall()
        body = BoxLayout(orientation='vertical', spacing=dp(6))
        scroll = ScrollView()
        listing = BoxLayout(orientation='vertical', size_hint_y=None, spacing=dp(6))
        listing.bind(minimum_height=listing.setter('height'))
        popup = Popup(title='实际执行的软件操作', content=body, size_hint=POPUP_LARGE)
        for row in rows:
            info = field(row['name'] + (' · 已撤销' if row['undone'] else ' · 已执行') + '\n' + row['result'],
                         readonly=True, size_hint_y=None, height=dp(110))
            listing.add_widget(info)
            if row['before_state'] and not row['undone']:
                def undo(value=row['id']):
                    try:
                        self.history.undo_action(value)
                        popup.dismiss()
                        self.render()
                        self.notice('操作已撤销')
                    except ValueError as exc:
                        self.notice(str(exc))
                listing.add_widget(button('撤销此操作', undo, size_hint_y=None, height=dp(36)))
        scroll.add_widget(listing)
        body.add_widget(scroll)
        body.add_widget(button('关闭', popup.dismiss, size_hint_y=None, height=dp(36)))
        popup.open()

    def view_saved_files(self, files):
        body = BoxLayout(orientation='vertical')
        query = field(hint_text='查找原文关键词或“第3页”', multiline=False, size_hint_y=None, height=dp(40))
        body.add_widget(query)
        content = field('\n\n'.join(item['name'] + '\n' + item['content'] for item in files), readonly=True)
        body.add_widget(content)
        feedback = label('', size_hint_y=None, height=dp(24))
        feedback.font_size = dp(11)
        body.add_widget(feedback)
        def find(*_):
            value = query.text.strip()
            index = content.text.lower().find(value.lower()) if value else -1
            if index < 0:
                feedback.text = '未找到匹配内容'
                return
            content.cursor = content.get_cursor_from_index(index)
            content.select_text(index, index + len(value))
            feedback.text = '已定位并选中原文'
        body.add_widget(button('定位原文', find, size_hint_y=None, height=dp(34)))
        query.bind(on_text_validate=find)
        popup = Popup(title='已发送附件', content=body, size_hint=POPUP_LARGE)
        body.add_widget(button('关闭', popup.dismiss, tone='ghost', size_hint_y=None, height=dp(44)))
        popup.open()

    def project_citations(self, text):
        ids = [int(value) for value in re.findall(r'\[项目文件(\d+)\]', text)]
        values = {item['id']: item for item in self.history.library(self.chat_id)}
        selected = [values[value] for value in dict.fromkeys(ids) if value in values]
        if selected:
            self.view_saved_files([{'name': item['name'] + f" · v{item['version']}", 'content': item['content']} for item in selected])
        else:
            self.notice('此回答未引用可定位的项目文件')

    @mainthread
    def mark_capability(self, capability):
        import json
        if self.closed:
            return
        row = self.history.db.execute('SELECT data FROM model_capabilities WHERE provider=? AND model=?',
                                     (self.config.api_base_url, self.config.model)).fetchone()
        data = json.loads(row[0]) if row else {}
        data[capability] = '已实际使用成功'
        with self.history.db:
            self.history.db.execute('INSERT OR REPLACE INTO model_capabilities VALUES (?,?,?)',
                (self.config.api_base_url, self.config.model, json.dumps(data)))

    def add_actions(self, box, node):
        box.source_label.parent.remove_widget(box.source_label)
        header = BoxLayout(size_hint_y=None, height=dp(24) * appearance.font_scale, spacing=dp(4))
        role = '你' if node['role'] == 'user' else (node['model'] or 'AI')
        who = label(role)
        who.font_size = dp(12) * appearance.font_scale
        who.shorten = True
        who.shorten_from = 'right'
        who.color = theme.VFD_BLUE if node['role'] == 'user' else theme.VFD_CYAN
        header.add_widget(who)
        clock = label(timestamp(node['created']), size_hint_x=None, width=dp(44) * appearance.font_scale)
        clock.font_size = dp(11) * appearance.font_scale
        clock.color = theme.TEXT_MUTED
        header.add_widget(clock)
        header.add_widget(self.icon_button('⋮', lambda: self.message_menu(node)))
        box.add_widget(header, index=len(box.children))
        if node['role'] == 'assistant':
            state = {'complete': '完成', 'generating': '生成中', 'failed': '失败',
                     'cancelled': '已停止', 'interrupted': '已中断'}.get(node['state'], node['state'])
            if node['state'] != 'complete':
                meta = label(state, size_hint_y=None, height=dp(20))
                meta.font_size = dp(11) * appearance.font_scale
                meta.color = theme.VFD_ORANGE if node['state'] in ('failed', 'interrupted') else theme.TEXT_SECONDARY
                box.add_widget(meta)
            if node['error']:
                problem = message(node['error'])
                problem.font_size = dp(11) * appearance.font_scale
                problem.color = theme.VFD_ORANGE
                box.add_widget(problem)
        siblings = self.history.siblings(node)
        if len(siblings) > 1:
            actions = BoxLayout(size_hint_y=None, height=dp(26), size_hint_x=None, width=dp(112))
            index = siblings.index(node['id'])
            actions.add_widget(self.icon_button('‹', lambda: self.select_branch(siblings[(index - 1) % len(siblings)])))
            actions.add_widget(label(f'{index + 1}/{len(siblings)}'))
            actions.add_widget(self.icon_button('›', lambda: self.select_branch(siblings[(index + 1) % len(siblings)])))
            box.add_widget(actions)

    def message_menu(self, node):
        actions = [('复制消息', lambda: Clipboard.copy(node['text']))] if node['text'] else []
        if node['role'] == 'assistant':
            code = [(value, lang) for kind, value, lang in markdown_blocks(node['text']) if kind == 'code' and value]
            if len(code) == 1:
                actions.append(('复制代码', lambda: Clipboard.copy(code[0][0])))
            elif code:
                actions.append(('复制代码…', lambda: self.action_sheet('选择代码块', [
                    (f'代码 {index} · {lang or "纯文本"}', lambda value=value: Clipboard.copy(value))
                    for index, (value, lang) in enumerate(code, 1)])))
        actions.append(('引用并提问', lambda: self.quote_message(node)))
        actions.append(None)  # copy / quote  |  edit / regenerate / review
        if node['role'] == 'user':
            actions.append(('编辑并创建分支', lambda: self.edit_message(node)))
            from .lan_opencode import retry_choices
            if any(row['id'] == node['id'] for row in retry_choices(self.history.db, node['chat_id'])):
                actions.append(('重跑此 OpenCode 任务', lambda: self.retry_opencode(node['id'])))
        else:
            actions.append(('重试 / 重新生成', lambda: self.regenerate(node)))
            if node['text'] and node['state'] == 'complete':
                actions.append(('请另一模型复核（额外1次调用）', lambda: self.choose_reviewer(node)))
            actions.append(None)  # records that never call a model
            if self.history.db.execute('SELECT 1 FROM answer_reviews WHERE message_id=?', (node['id'],)).fetchone():
                actions.append(('查看已有复核（不调用模型）', lambda: self.show_answer_reviews(node['id'])))
            discussion = self.history.db.execute('SELECT content FROM collaborations WHERE reply_id=?', (node['id'],)).fetchone()
            if discussion:
                actions.append(('查看多模型讨论', lambda: self.view_discussion(discussion[0])))
            if re.search(r'\[项目文件\d+\]', node['text']):
                actions.append(('定位引用文件原文', lambda: self.project_citations(node['text'])))
            row = self.history.db.execute('SELECT content FROM web_sources WHERE reply_id=?', (node['id'],)).fetchone()
            if row:
                actions.append(('查看网页来源', lambda: self.view_web_sources(row[0])))
        if node['role'] == 'user':
            actions.append(None)
        actions.extend([('消息详情', lambda: self.message_details(node)),
                        ('删除此分支', lambda: self.delete_message(node))])
        self.action_sheet('消息操作', actions)

    def choose_reviewer(self, node):
        if self.busy or self.review_busy:
            return self.notice('请等当前任务完成')
        profiles = [value for value in Config.profiles() if not (
            value['model'] == node['model'] and (urlparse(value['api_base_url']).hostname or '') == node['provider'])]
        if not profiles:
            return self.notice('请先添加另一个模型配置')
        self.action_sheet('选择复核模型 · 仅1次调用，不自动整合', [
            (value['model'] + ' / ' + (urlparse(value['api_base_url']).hostname or ''),
             lambda profile=value: self.start_answer_review(node, profile)) for value in profiles])

    def start_answer_review(self, node, profile):
        if self.busy or self.review_busy:
            return
        source = self.history.node(node['parent_id'])
        question = source['text'] if source else '原问题不可用，请仅检查回答内部一致性'
        if source:
            cached = self.history.db.execute('SELECT text FROM audio_parses WHERE message_id=?', (source['id'],)).fetchone()
            if cached:
                question = cached[0]
        body = BoxLayout(orientation='vertical', spacing=dp(6))
        output = field('正在独立复核…', readonly=True)
        body.add_widget(output)
        popup = Popup(title='复核 / ' + profile['model'], content=body, size_hint=POPUP_LARGE)
        cancel = threading.Event()
        self.review_cancel = cancel
        self.review_busy = True
        popup.bind(on_dismiss=lambda *_: cancel.set())
        body.add_widget(button('关闭 / 停止', popup.dismiss, tone='ghost', size_hint_y=None, height=dp(44)))
        popup.open()
        def worker():
            try:
                text = review_answer(profile, question, node['text'], cancel, self.model_call)
                error = '' if text.strip() else '模型没有返回复核正文'
            except Exception as exc:
                text, error = '', str(exc) if isinstance(exc, ValueError) else '复核失败，请检查网络与模型'
            self.finish_answer_review(node['id'], profile, text, error, cancel, output)
        threading.Thread(target=worker, daemon=True).start()

    @mainthread
    def finish_answer_review(self, message_id, profile, text, error, cancel, output):
        self.review_busy = False
        if self.closed or cancel.is_set():
            return
        output.text = error or text
        if not error and self.history.node(message_id):
            with self.history.db:
                self.history.db.execute('INSERT INTO answer_reviews(message_id,model,provider,text) VALUES (?,?,?,?)',
                    (message_id, profile['model'], urlparse(profile['api_base_url']).hostname or '', text))
            self.notice('复核已保存；未调用主模型再次整合')

    def show_answer_reviews(self, message_id):
        rows = self.history.db.execute('SELECT * FROM answer_reviews WHERE message_id=? ORDER BY id', (message_id,)).fetchall()
        body = BoxLayout(orientation='vertical')
        body.add_widget(field('\n\n────────\n\n'.join(row['model'] + ' · ' + timestamp(row['created'], full=True) + '\n' + row['text'] for row in rows), readonly=True))
        popup = Popup(title='已保存的复核意见', content=body, size_hint=POPUP_LARGE)
        body.add_widget(button('关闭', popup.dismiss, tone='ghost', size_hint_y=None, height=dp(44)))
        popup.open()

    def quote_message(self, node):
        excerpt = node['text'][:2500]
        self.input.text = '引用 ' + ('我的消息' if node['role'] == 'user' else node['model'] or 'AI') + '：\n' + '\n'.join('> ' + line for line in excerpt.splitlines()) + '\n\n我的问题：'
        self.input.focus = True

    def view_discussion(self, serialized):
        import json
        parts = []
        for item in json.loads(serialized):
            parts.append(item['model'] + '\n' + item.get('proposal', item.get('error', '')) +
                         '\n\n交叉评审：\n' + item.get('review', item.get('review_error', '未开启或未参与')))
        body = BoxLayout(orientation='vertical')
        body.add_widget(field('\n\n────────\n\n'.join(parts), readonly=True))
        popup = Popup(title='协作过程 / 最终答复由主模型整合', content=body, size_hint=POPUP_LARGE)
        body.add_widget(button('关闭', popup.dismiss, tone='ghost', size_hint_y=None, height=dp(44)))
        popup.open()

    def view_web_sources(self, serialized):
        import json
        import webbrowser
        self.action_sheet('网页来源', [(item['title'][:60], lambda url=item['url']: webbrowser.open(url))
                                   for item in json.loads(serialized)])

    def message_details(self, node):
        text = f"发送时间：{timestamp(node['created'], full=True)}\n\n模型：{node['model'] or '未记录'}\n服务商：{node['provider'] or '未记录'}\n状态：{node['state']}"
        body = BoxLayout(orientation='vertical', spacing=dp(8))
        body.add_widget(message(text))
        popup = fit_popup(Popup(title='消息详情', content=body), body)
        body.add_widget(button('关闭', popup.dismiss, tone='ghost', size_hint_y=None, height=dp(44)))
        popup.open()

    def select_branch(self, message_id):
        if self.busy:
            return self.notice('请先停止当前回答')
        self.history.select(message_id)
        self.editing = None
        self.follow = True
        self.render()

    def edit_message(self, node):
        if self.busy:
            return self.notice('请先停止当前回答')
        body = BoxLayout(orientation='vertical', spacing=dp(8))
        editor = field(node['text'], multiline=True)
        body.add_widget(editor)
        body.add_widget(label('发送后创建新分支；原问题和后续回答仍保留。', size_hint_y=None, height=dp(40)))
        popup = Popup(title='编辑问题 / 新分支', content=body, size_hint=POPUP_FORM)
        def submit():
            if not editor.text.strip() and not node['image'] and not self.history.files(node['id']):
                return
            self.editing = node['parent_id']
            self.input.text = editor.text
            self.pending_image = node['image']
            self.pending_files = self.history.files(node['id'])
            popup.dismiss()
            self.send(edit=True)
        body.add_widget(button('创建分支并发送', submit, tone='primary', size_hint_y=None, height=dp(44)))
        body.add_widget(button('取消', popup.dismiss, tone='ghost', size_hint_y=None, height=dp(44)))
        popup.open()

    def regenerate(self, node):
        if self.busy:
            return self.notice('请先停止当前回答')
        if not node['parent_id']:
            return
        if node['model'] == 'Harness':
            from .harness_collaboration import STATUS_NAME
            return self.start_reply(node['parent_id'], direct=STATUS_NAME)
        self.start_reply(node['parent_id'])

    def delete_message(self, node):
        if self.busy:
            return self.notice('请先停止当前回答')
        body = BoxLayout(orientation='vertical', spacing=dp(8))
        body.add_widget(message('删除这条消息及其后续分支？其他版本保留。'))
        popup = fit_popup(Popup(title='删除分支', content=body), body)
        def remove():
            self.history.remove_branch(node['id'])
            self.render()
            popup.dismiss()
        body.add_widget(button('确认删除', remove, tone='danger', size_hint_y=None, height=dp(44)))
        body.add_widget(button('取消', popup.dismiss, tone='ghost', size_hint_y=None, height=dp(44)))
        popup.open()

    def new_chat(self):
        if self.busy:
            return self.notice("请先停止当前回答")
        self.persist_draft()
        self.draft_event.cancel()
        project = self.history.project(self.chat_id)
        temporary = self.history.is_temporary(self.chat_id)
        self.leave_temporary()
        self.chat_id = self.history.create(project_id=None if temporary else project['id'])
        self.speaker.stop(notify=False)
        self.input.text = ""
        self.clear_image()
        self.follow = True
        self.render()

    def open_history(self):
        if self.busy:
            return self.notice("请先停止当前回答")
        body = BoxLayout(orientation="vertical", spacing=dp(6), padding=dp(12), size_hint_x=None, width=dp(340))
        fx.chassis(body)
        search = field(hint_text='搜索标题与全部消息', multiline=False, size_hint_y=None, height=dp(44))
        body.add_widget(search)
        body.add_widget(button('＋ 新对话', lambda: (popup.dismiss(), self.new_chat()), accent=True, size_hint_y=None, height=dp(44)))
        scroll = ScrollView()
        listing = BoxLayout(orientation="vertical", size_hint_y=None, spacing=dp(6))
        listing.bind(minimum_height=listing.setter("height"))
        popup = ModalView(size_hint=(1, 1), background='', background_color=(0, 0, 0, 0), overlay_color=theme.OVERLAY)
        layout = BoxLayout()
        layout.add_widget(body)
        dismiss = button('', popup.dismiss)
        dismiss.background_color = (0, 0, 0, 0)
        layout.add_widget(dismiss)
        popup.add_widget(layout)
        def resize_sidebar(*_):
            body.width = min(dp(340), popup.width * .88)
        popup.bind(width=resize_sidebar)
        resize_sidebar()
        def populate(*_):
            listing.clear_widgets()
            group = None
            for chat in self.history.search(search.text.strip()):
                cid, title = chat['id'], chat['title']
                updated = local_time(chat['updated'])
                day = updated.strftime('%Y-%m-%d') if updated else '时间未知'
                category = '置顶' if chat['pinned'] else ('今天' if day == date.today().isoformat() else day)
                if category != group:
                    heading = label(category, size_hint_y=None, height=dp(30))
                    heading.font_size = dp(12) * appearance.font_scale
                    heading.color = theme.TEXT_PRIMARY
                    listing.add_widget(heading)
                    group = category
                row = BoxLayout(orientation='vertical', size_hint_y=None, height=dp(72), spacing=dp(1), padding=[dp(4), dp(3)])
                surface(row, theme.PANEL)
                if cid == self.chat_id:
                    fx.surface(row, 'glass', theme.VFD_CYAN, cut=6)
                def select(chat_id=cid):
                    self.persist_draft()
                    self.draft_event.cancel()
                    self.leave_temporary()
                    self.chat_id = chat_id
                    self.input.text = self.history.draft(chat_id)
                    self.clear_image()
                    self.follow = True
                    match = self.history.matching_message(chat_id, search.text.strip()) if search.text.strip() else None
                    if match:
                        self.history.select(match['id'])
                    self.render(focus_id=match['id'] if match else None)
                    popup.dismiss()
                title_row = BoxLayout(size_hint_y=None, height=dp(42))
                title_button = button(title, select)
                title_button.halign = 'left'
                title_button.valign = 'middle'
                title_button.shorten = True
                title_button.shorten_from = 'right'
                title_button.bind(size=lambda w, s: setattr(w, 'text_size', (max(1, s[0] - dp(12)), s[1])))
                title_button.color = theme.VFD_CYAN if cid == self.chat_id else theme.TEXT_PRIMARY
                title_button.background_color = (0, 0, 0, 0)
                title_row.add_widget(title_button)
                def options(chat_id=cid, chat_title=title, pinned=chat['pinned']):
                    self.action_sheet('对话操作', [
                        ('取消置顶' if pinned else '置顶', lambda: (self.history.pin(chat_id), populate())),
                        ('重命名', lambda: self.rename(chat_id, chat_title, popup)),
                        ('删除对话', lambda: self.confirm_delete(chat_id, popup))])
                title_row.add_widget(self.icon_button('⋮', options))
                row.add_widget(title_row)
                stamp = label('更新于 ' + timestamp(chat['updated'], full=True), size_hint_y=None, height=dp(22))
                stamp.font_size = dp(11) * appearance.font_scale
                stamp.padding = (dp(6), 0)
                stamp.color = theme.TEXT_MUTED
                row.add_widget(stamp)
                listing.add_widget(row)
        search.bind(text=populate)
        populate()
        scroll.add_widget(listing)
        body.add_widget(scroll)
        body.add_widget(button("关闭", popup.dismiss, size_hint_y=None, height=dp(44)))
        popup.open()
        fx.reveal(body, dx=-24)

    def rename(self, cid, title, parent):
        body = BoxLayout(orientation="vertical", spacing=dp(8))
        value = field(title, multiline=False, size_hint_y=None, height=dp(44))
        body.add_widget(value)
        popup = fit_popup(Popup(title="重命名", content=body), body)
        def save():
            self.history.rename(cid, value.text)
            popup.dismiss()
            parent.dismiss()
            self.open_history()
        body.add_widget(button("保存", save, tone='primary', size_hint_y=None, height=dp(44)))
        body.add_widget(button("取消", popup.dismiss, tone='ghost', size_hint_y=None, height=dp(44)))
        popup.open()

    def confirm_delete(self, cid, parent):
        body = BoxLayout(orientation="vertical", spacing=dp(8))
        body.add_widget(message("删除后无法恢复，确认删除？"))
        popup = fit_popup(Popup(title="删除对话", content=body), body)
        def delete():
            self.history.delete(cid)
            if cid == self.chat_id:
                chats = self.history.chats()
                self.chat_id = chats[0][0] if chats else self.history.create()
                self.render()
            popup.dismiss()
            parent.dismiss()
        body.add_widget(button("确认删除", delete, tone='danger', size_hint_y=None, height=dp(44)))
        body.add_widget(button("取消", popup.dismiss, tone='ghost', size_hint_y=None, height=dp(44)))
        popup.open()
