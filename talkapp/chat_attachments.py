"""Images, documents and voice input attached to the next message."""
import threading
from kivy.clock import Clock, mainthread
from kivy.metrics import dp
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.filechooser import FileChooserListView
from kivy.uix.popup import Popup
from .client import image_data, image_list
from .reading import read_document
from .widgets import button, field


class AttachmentMixin:
    def attachment_menu(self):
        self.action_sheet('添加', [('图片', self.pick_image), ('拍照', self.take_photo), ('文件 / PDF / Word', self.pick_document),
                                  *([('语音转文字 · 发给电脑 OpenCode', self.android.voice)] if self.android else []),
                                  ('查看已选附件', self.preview_files)])

    def take_photo(self):
        if not self.android:
            return self.notice('拍照在安卓端使用；电脑可选择已有图片')
        self.android.take_photo()

    def pick_document(self):
        if self.busy:
            return
        if self.android:
            return self.android.pick_document()
        chooser = FileChooserListView(filters=['*.pdf', '*.docx', '*.txt', '*.md', '*.csv', '*.json', '*.py'])
        body = BoxLayout(orientation='vertical')
        body.add_widget(chooser)
        popup = Popup(title='选择文件', content=body, size_hint=(.94, .85))
        body.add_widget(button('选择', lambda: (self.attach_document(chooser.selection[0]), popup.dismiss()) if chooser.selection else None,
                               size_hint_y=None, height=dp(40)))
        popup.open()

    def attach_document(self, path):
        if len(self.pending_files) >= 3:
            return self.notice('每条消息最多3个文件')
        def worker():
            try:
                value = read_document(path)
                Clock.schedule_once(lambda _: self.document_ready(value))
            except Exception as exc:
                self.notice(str(exc) if isinstance(exc, ValueError) else '文件读取失败')
        threading.Thread(target=worker, daemon=True).start()

    def document_ready(self, value):
        if self.closed:
            return
        if len(self.pending_files) >= 3:
            return self.notice('每条消息最多3个文件')
        self.pending_files.append(value)
        self.attachment.height, self.attachment.opacity = dp(32), 1
        self.attachment.text = f'已选 {len(self.pending_files)} 个文件 · 点击预览/移除'

    def android_document(self, path):
        try:
            value = read_document(path)
            Clock.schedule_once(lambda _: self.document_ready(value))
        except Exception:
            self.notice('文档读取失败，请检查格式或是否加密')

    def android_backup(self, path):
        from pathlib import Path
        payload = Path(path).read_bytes()
        Clock.schedule_once(lambda _: self.action_sheet('恢复会覆盖当前历史', [
            ('确认恢复', lambda: self.restore_data(payload, getattr(self, 'restore_password', '')))]))

    def preview_files(self):
        body = BoxLayout(orientation='vertical', spacing=dp(6))
        popup = Popup(title='附件预览', content=body, size_hint=(.94, .8))
        text = '\n\n'.join(item['name'] + '\n' + item['content'][:6000] for item in self.pending_files)
        body.add_widget(field(text or '暂无文件（图片可点击原附件条移除）', readonly=True))
        for index, value in enumerate(image_list(self.pending_image)):
            body.add_widget(button(f'预览图片 {index + 1}', lambda item=value: self.view_image(item), size_hint_y=None, height=dp(32)))
        body.add_widget(button('移除所有附件', lambda: (self.clear_image(), popup.dismiss()), size_hint_y=None, height=dp(40)))
        body.add_widget(button('关闭', popup.dismiss, size_hint_y=None, height=dp(36)))
        popup.open()

    def clear_image(self):
        self.pending_image = None
        self.pending_files = []
        self.attachment.text = ""
        self.attachment.height = 0
        self.attachment.opacity = 0

    def pick_image(self):
        if self.busy:
            return
        if self.android:
            try:
                self.android.pick_image()
            except Exception:
                self.notice("无法打开系统图片选择器")
            return
        body = BoxLayout(orientation="vertical")
        chooser = FileChooserListView(filters=["*.png", "*.jpg", "*.jpeg", "*.webp"], multiselect=True)
        body.add_widget(chooser)
        popup = Popup(title="选择图片", content=body, size_hint=(.95, .85))
        def choose():
            if chooser.selection:
                for path in chooser.selection[:4]:
                    self.attach_image(path)
                popup.dismiss()
        body.add_widget(button("选择", choose, size_hint_y=None, height=dp(44)))
        popup.open()

    def attach_image(self, path):
        # Encode before Android's temporary file is removed.
        try:
            data = image_data(path)
            Clock.schedule_once(lambda _: self.set_image(data))
        except Exception:
            self.notice("图片无法解码，请选择 JPEG、PNG 或 WebP 图片")

    def set_image(self, data):
        import json
        images = image_list(self.pending_image)
        if len(images) >= 4:
            return self.notice('每条消息最多4张图片')
        images.append(data)
        self.pending_image = json.dumps(images)
        self.attachment.text = f'已选 {len(images)} 张图片 · 点击预览/移除'
        self.attachment.height = dp(44)
        self.attachment.opacity = 1

    def voice(self):
        if self.busy:
            return self.notice('请先停止当前回答')
        try:
            self.config.validate()
        except ValueError as exc:
            return self.notice(str(exc))
        from .voice_chat import VoiceSession
        self.voice_session = VoiceSession(self)
        self.voice_session.open()

    def send_audio(self, payload):
        if self.busy:
            return self.notice('请等当前回答结束后再发送语音')
        try:
            self.config.validate()
        except ValueError as exc:
            return self.notice(str(exc))
        path = self.history.path(self.chat_id)
        if path and path[-1]['role'] == 'user':
            return self.notice('请先处理上一条尚未回答的消息')
        message = self.history.append(self.chat_id, 'user', '（语音消息）', payload)
        self.start_reply(message)

    @mainthread
    def receive_voice(self, text):
        self.input.text += text
        self.notice("语音已转为文字，可修改后发送")
