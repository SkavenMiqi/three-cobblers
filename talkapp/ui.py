import threading
from dataclasses import replace
from kivy.clock import Clock, mainthread
from kivy.metrics import dp
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.label import Label
from kivy.uix.popup import Popup
from kivy.uix.scrollview import ScrollView
from kivy.uix.textinput import TextInput
from kivy.utils import platform
from .backup import BackupService
from .marquee import MarqueeButton, MarqueeLabel
from .speech import Speaker
from .storage import Config, History
from . import theme
from .legacy_widgets import surface
from utils import fx
from utils.appearance import state as appearance
from .widgets import POPUP_FORM, Toast, button, divider, label
from .chat_harness import HarnessMixin
from .chat_workspace import WorkspaceMixin
from .chat_progress import ProgressMixin
from .chat_attachments import AttachmentMixin
from .chat_messages import MessageListMixin
from .chat_reply import ReplyMixin


class ChatView(HarnessMixin, WorkspaceMixin, ProgressMixin, AttachmentMixin, MessageListMixin, ReplyMixin, BoxLayout):
    MESSAGE_PAGE_SIZE = 30

    def __init__(self, **kwargs):
        super().__init__(orientation="vertical", **kwargs)
        surface(self, theme.CHASSIS)
        fx.chassis(self)
        self.history = History()
        self.history.recover_interrupted()
        self.lan_host = self.lan_sync_event = self.lan_refresh_event = None
        self.mcp_bridge = None
        self.lan_sync_pending = False
        self.lan_sync_cancel = None
        self.resume_lan_sync = False
        self.lan_opencode_busy = False
        self.lan_routing = False
        self.harness_permissions = {}
        self.harness_observe_pending = False
        self.harness_observe_ack = None
        self.harness_connected = None
        self.output_slider = None
        self.config = Config.load()
        chats = self.history.chats()
        self.chat_id = chats[0][0] if chats else self.history.create()
        self.busy = False
        self.cancel = threading.Event()
        self.pending_image = None
        self.pending_files = []
        self.digest_inflight = set()
        self.history_summary_jobs = set()
        self.history_summary_cancel = threading.Event()
        self.title_tasks = 0
        self.progress_jobs = set()
        self.review_cancel = threading.Event()
        self.review_busy = False
        self.android = None
        self.closed = False
        self.toast = Toast()
        self.voice_session = None
        self.speaker = Speaker(self.speech_notice)
        self.reply_id = None
        self.latest = ''
        self.editing = None
        self.follow = True
        self.reply_pending = None
        self.visible_message_ids = []
        self.bottom_event = Clock.create_trigger(self._scroll_bottom, .05)
        self.flush_event = Clock.schedule_interval(self.flush_reply, .12)
        self.backups = BackupService(self.notice)
        self.backup_event = Clock.schedule_interval(lambda _: self.backups.run(), 300)
        Clock.schedule_once(lambda _: self.backups.run(), 5)
        Clock.schedule_once(lambda _: self.summarize_in_background(replace(self.config)) if not self.closed else None, 8)
        self.memory_event = Clock.schedule_interval(lambda _: self.summarize_in_background(replace(self.config)) if not self.closed else None, 120)
        self.indexing = False
        self.index_event = Clock.schedule_interval(self.build_recall_index, 4)
        Clock.schedule_once(self.restore_lan_auto_sync, 0)
        if platform == 'win':
            self.opencode_task_event = Clock.schedule_interval(lambda _: self.pump_lan_opencode(), 1)
        if platform == "android":
            from .platform_input import AndroidInput
            from .harness_setup import publish
            from .storage import data_dir
            try:
                publish(data_dir())
            except OSError:
                pass  # Setup export must not prevent the app from opening.
            self.android = AndroidInput(self.attach_image, self.receive_voice, self.notice, self.android_document, self.android_backup)
            self.harness_inbox_ready = False
            self.harness_observe_event = Clock.schedule_interval(self.sync_current_harness, 2)
        top = BoxLayout(size_hint_y=None, height=dp(46), spacing=dp(4), padding=[dp(10), dp(3)])
        surface(top, theme.PANEL_RAISED, theme.METAL_LIGHT)
        fx.surface(top, 'panel', theme.VFD_BLUE, cut=5)
        self.status_dot = Label(text="●", color=theme.VFD_CYAN if self.config.api_key else theme.TEXT_MUTED,
                                font_size=dp(12), size_hint_x=None, width=dp(18))
        top.add_widget(self.status_dot)
        self.status = MarqueeLabel(text='找不到 Harness' if self.android else self.config.model,
                                  size_hint_x=1, font_size=dp(12), color=theme.TEXT_MUTED)
        top.add_widget(self.status)
        # Model selection is available by tapping the model label; fewer permanent tools.
        self.status.bind(on_touch_down=lambda w, touch: self.model_label_touch(w, touch))
        pairing = button('Harness' if self.android else '配对',
                         self.open_opencode_direct if self.android else self.open_lan_pairing,
                         size_hint_x=None, width=dp(76 if self.android else 60))
        pairing.background_color = (0, 0, 0, 0)
        pairing.color = theme.TEXT_MUTED if self.android else theme.TEXT_SECONDARY
        self.harness_indicator = pairing if self.android else None
        top.add_widget(pairing)
        menu = button("[font=Symbols]☰[/font]", self.open_history, markup=True, size_hint_x=None, width=dp(44))
        menu.font_size = dp(16)
        menu.background_color = (0, 0, 0, 0)
        menu.color = theme.TEXT_SECONDARY
        top.add_widget(menu)
        top.add_widget(self.icon_button('⋮', self.conversation_menu))
        self.add_widget(top)
        # Context budget lives in 工作台 → 设置与数据 → 上下文与能力; no hidden label to refresh.
        self.summary_button = None
        shortcuts = BoxLayout(size_hint_y=None, height=dp(44), spacing=dp(6), padding=[dp(4), dp(2)])
        for caption, prompt in [('聊聊今天', '我想和你聊聊今天发生的事。'),
                                ('帮我分析', '我有个问题，想请你帮我一起分析。'),
                                ('学习助手', '我想学习一个新知识，请先问问我想学什么。')]:
            shortcut = button(caption, lambda text=prompt: self.fill_prompt(text))
            shortcut.color = theme.VFD_BLUE
            shortcuts.add_widget(shortcut)
        self.shortcuts = shortcuts
        self.scroll = ScrollView(do_scroll_x=False)
        self.scroll.bind(on_touch_down=self.reading_scroll)
        self.messages = BoxLayout(orientation="vertical", size_hint_y=None, spacing=dp(12), padding=[dp(12), dp(10)])
        self.messages.bind(minimum_height=self.messages.setter("height"))
        self.harness_reports_dirty = False
        self.scroll.add_widget(self.messages)
        self.add_widget(self.scroll)
        self.attachment = button("", self.preview_files, size_hint_y=None, height=0, opacity=0)
        self.add_widget(self.attachment)
        self.progress_button = MarqueeButton(text='进度 0/0', size_hint_y=None, height=dp(32),
                                             font_size=dp(12) * appearance.font_scale,
                                             color=theme.VFD_CYAN, inset=dp(12))
        self.progress_button.bind(on_release=lambda *_: self.open_progress())
        surface(self.progress_button, theme.DISPLAY_GLASS, theme.HAIRLINE, top=True)
        self.add_widget(self.progress_button)
        controls = BoxLayout(size_hint_y=None, height=dp(62), spacing=dp(6), padding=[dp(10), dp(7)])
        surface(controls, theme.PANEL, theme.METAL_LIGHT, top=True)
        fx.surface(controls, 'panel', theme.VFD_BLUE, cut=4)
        image_button = button("[font=Symbols]+[/font]", self.attachment_menu, markup=True, size_hint_x=None, width=dp(44))
        image_button.background_color, image_button.color = theme.METAL_DARK, theme.VFD_ORANGE
        image_button.font_size = dp(21)
        controls.add_widget(image_button)
        voice_button = button('', lambda: None, markup=True, size_hint_x=None, width=dp(44))
        from .widgets import microphone_icon
        microphone_icon(voice_button)
        voice_button.background_color, voice_button.color = theme.METAL_DARK, theme.VFD_CYAN
        voice_button.font_size = dp(19)
        controls.add_widget(voice_button)
        from .hold_voice import HoldVoice
        self.hold_voice = HoldVoice(self, voice_button)
        voice_button.bind(on_press=self.hold_voice.press, on_release=self.hold_voice.release)
        # Keep the bottom strip anchored when typing wraps or inserts newlines.
        # TextInput scrolls its own content to keep the cursor visible.
        self.input = TextInput(multiline=True, font_size=dp(14) * appearance.font_scale, foreground_color=theme.TEXT_PRIMARY,
                               background_normal="", background_active="", background_color=theme.DISPLAY_GLASS,
                               cursor_color=theme.VFD_CYAN, padding=[dp(10), dp(6)],
                               hint_text="输入消息…", hint_text_color=theme.TEXT_MUTED)
        controls.add_widget(self.input)
        self.send_button = button("[font=Symbols]↑[/font]", self.send, markup=True, size_hint_x=None, width=dp(48))
        self.send_button.background_color, self.send_button.color = theme.VFD_BLUE, (.05, .05, .08, 1)
        self.send_button.font_size = dp(21)
        controls.add_widget(self.send_button)
        self.add_widget(controls)
        self.draft_event = Clock.create_trigger(self.persist_draft, .6)
        self.input.bind(text=lambda *_: self.draft_event())
        self.input.text = self.history.draft(self.chat_id)
        self.render()
        appearance.bind(font_scale=self.font_changed)

    def font_changed(self, *_):
        if self.closed:
            return
        self.input.font_size = dp(14) * appearance.font_scale
        self.progress_button.font_size = dp(12) * appearance.font_scale
        self.render()

    def font_settings(self):
        body = BoxLayout(orientation='vertical', spacing=dp(10), padding=dp(12))
        popup = Popup(title='字体大小', content=body, size_hint=POPUP_FORM)
        preview = label('今天想聊点什么？\n文字大小会立即生效，并在下次打开时保留。')
        preview.bind(size=lambda w, s: setattr(w, 'text_size', (s[0], s[1])))
        body.add_widget(preview)
        def choose(value):
            appearance.set_font_scale(value)
            preview.font_size = dp(16) * value
            for scale, control in choices:
                control.color = theme.VFD_CYAN if scale == value else theme.TEXT_SECONDARY
        choices = []
        for caption, scale in [('小', .9), ('标准', 1.0), ('大', 1.25), ('特大', 1.5)]:
            control = button(caption, lambda value=scale: choose(value), size_hint_y=None, height=dp(44))
            choices.append((scale, control))
            body.add_widget(control)
        choose(appearance.font_scale if appearance.font_scale in (.9, 1.0, 1.25, 1.5) else 1.0)
        body.add_widget(button('关闭', popup.dismiss, tone='ghost', size_hint_y=None, height=dp(44)))
        popup.open()

    def icon_button(self, glyph, callback, color=None):
        item = button('[font=Symbols]' + glyph + '[/font]', callback, markup=True,
                      size_hint_x=None, width=dp(44))
        item.background_color = (0, 0, 0, 0)
        item.color = color or theme.TEXT_SECONDARY
        return item

    def action_sheet(self, title, actions):
        from kivy.core.window import Window
        body = BoxLayout(orientation='vertical', spacing=dp(6), padding=dp(8))
        popup = Popup(title=title, content=body, size_hint=(.88, None),
                      height=Window.height * .85)
        scroll = ScrollView(do_scroll_x=False, always_overscroll=False)
        items = BoxLayout(orientation='vertical', spacing=dp(4), size_hint_y=None)
        items.bind(minimum_height=items.setter('height'))
        # None entries separate groups. Destructive entries form the last group, in red,
        # so they are never tapped by habit.
        actions = list(actions)
        destructive = [item for item in actions if item is not None and '删除' in item[0]]
        grouped = [item for item in actions if item is None or '删除' not in item[0]]
        if destructive:
            grouped += [None, *destructive]
        ordered = []
        for item in grouped:
            if item is None and (not ordered or ordered[-1] is None):
                continue
            ordered.append(item)
        while ordered and ordered[-1] is None:
            ordered.pop()
        for entry in ordered:
            if entry is None:
                items.add_widget(divider())
                continue
            caption, callback = entry
            def run(fn=callback):
                popup.dismiss()
                fn()
            items.add_widget(button(caption, run, tone='danger' if '删除' in caption else None,
                                    size_hint_y=None, height=dp(44) * appearance.font_scale))
        scroll.add_widget(items)
        body.add_widget(scroll)
        body.add_widget(button('取消', popup.dismiss, tone='ghost', size_hint_y=None, height=dp(44)))

        def fit_height(_):
            # Measure the space used by the wrapped title, padding and cancel button.
            chrome = popup.height - scroll.height
            popup.height = min(Window.height * .85, chrome + items.minimum_height)

        fit = Clock.create_trigger(fit_height)
        scroll.bind(height=fit)
        items.bind(minimum_height=fit)
        Window.bind(on_resize=fit)

        def stop_fitting(*_):
            Window.unbind(on_resize=fit)
            scroll.unbind(height=fit)
            items.unbind(minimum_height=fit)
            fit.cancel()

        popup.bind(on_dismiss=stop_fitting)
        popup.open()
        fit()

    def conversation_menu(self):
        self.action_sheet('工作台', [
            ('字体大小', self.font_settings), ('模型与多模型协作', self.switch_model),
            ('设置与数据', lambda: self.action_sheet('设置与数据', [('模型接口与外观', self.settings), ('联网与后台模型', self.text_options),
                ('用量统计', self.usage_view), ('上下文与能力', self.context_view), ('个人记忆', self.memory_manager),
                *([('局域网设备配对', self.open_lan_pairing)] if not self.android else []),
                *([('OpenCode 本机桥接', self.open_mcp_bridge)] if platform == 'win' else []),
                ('备份恢复', self.backup_settings), ('导出对话', self.export_chat)])),
            ('查找本对话', self.find_in_chat), ('回到最新消息', self.jump_bottom)])


    def persist_draft(self, *_):
        if not self.closed:
            self.history.save_draft(self.chat_id, self.input.text)


    @mainthread
    def notice(self, text):
        # Transient feedback floats above the input; the top label keeps the model / link state.
        if not self.closed and text:
            self.toast.show(text, anchor=self.progress_button)

    def show_status(self, text, color=theme.TEXT_MUTED):
        self.status.text = text
        self.status.color = color

    @mainthread
    def speech_notice(self, text):
        if self.closed:
            return
        if self.voice_session and self.voice_session.active:
            self.voice_session.speaker_status(text)
        else:
            self.notice(text)


    def shutdown(self):
        if self.closed:
            return
        if platform == 'win':
            self.opencode_task_event.cancel()
        self.stop_lan_sync()
        if self.mcp_bridge:
            self.mcp_bridge.close()
            self.mcp_bridge = None
        self.review_cancel.set()
        self.hold_voice.cancel()
        if self.busy and self.reply_id:
            pending = self.reply_pending
            text = pending[1] if pending and pending[0] == self.reply_id else self.latest
            self.history.checkpoint(self.reply_id, text, 'interrupted', '应用关闭，已保存收到的部分，可重新生成')
        self.persist_draft()
        self.draft_event.cancel()
        self.closed = True
        self.index_event.cancel()
        self.toast.close()
        appearance.unbind(font_scale=self.font_changed)
        if self.voice_session and self.voice_session.active:
            self.voice_session.close()
        self.speaker.close()
        self.cancel.set()
        self.history_summary_cancel.set()
        self.flush_event.cancel()
        self.bottom_event.cancel()
        self.backup_event.cancel()
        self.memory_event.cancel()
        if self.android:
            self.harness_observe_event.cancel()
            self.set_harness_status(None)
            self.android.close()
        self.leave_temporary()
        self.history.close()

    def pause(self):
        if platform == 'android' and self.lan_sync_event is not None:
            self.resume_lan_sync = True
            self.stop_lan_sync()
        self.hold_voice.cancel()
        self.flush_reply()
        self.persist_draft()
        if self.voice_session and self.voice_session.active:
            self.voice_session.dismiss()
        self.speaker.stop(notify=False)

    def resume(self):
        self.backups.run()
        if not self.closed:
            if self.resume_lan_sync:
                self.resume_lan_sync = False
                self.start_lan_sync()
            self.flush_reply()
