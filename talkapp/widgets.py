"""Shared chat controls: flat panel buttons, wrapped labels and glass text fields."""
from kivy.animation import Animation
from kivy.clock import Clock
from kivy.metrics import dp
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.button import Button
from kivy.uix.label import Label
from kivy.uix.textinput import TextInput
from kivy.uix.widget import Widget

from . import theme
from .legacy_widgets import surface
from utils import fx
from utils.appearance import state as appearance

BG = theme.PANEL_RAISED
CYAN = theme.VFD_CYAN
TEXT = theme.TEXT_PRIMARY


DANGER_FACE = tuple(c * .28 for c in theme.DANGER[:3]) + (1,)
# (background, text) per button tier; red stays reserved for destructive actions.
TONES = {
    'primary': (CYAN, theme.CHASSIS),
    'default': (BG, TEXT),
    'danger': (DANGER_FACE, theme.DANGER),
    'ghost': ((0, 0, 0, 0), theme.TEXT_SECONDARY),
}


def button(text, callback, accent=False, tone=None, **kwargs):
    face, ink = TONES[tone or ('primary' if accent else 'default')]
    item = Button(text=text, background_normal="", background_color=face,
                  color=ink, font_size=dp(14) * appearance.font_scale, **kwargs)
    item.bind(on_release=lambda *_: callback())
    return item


def microphone_icon(control):
    """A line microphone in standby; the recording dot replaces it on hold."""
    from kivy.graphics import Color, Line
    with control.canvas.after:
        ink = Color(*CYAN)
        capsule = Line(width=dp(.95))
        cradle = Line(width=dp(.95))
        stem = Line(width=dp(.95))
        foot = Line(width=dp(.95))

    def place(*_):
        ink.a = 0 if control.text else 1
        x, y = control.center
        capsule.rounded_rectangle = (x - dp(3.5), y - dp(3), dp(7), dp(13), dp(3.5))
        cradle.circle = (x, y + dp(.5), dp(7), 90, 270)
        stem.points = (x, y - dp(6.5), x, y - dp(10))
        foot.points = (x - dp(3), y - dp(10), x + dp(3), y - dp(10))

    control.bind(center=place, text=place)
    place()


class LedMeter(Widget):
    """Segmented LED bar: lit segments are completed steps, dark ones remain."""

    def __init__(self, done=0, total=0, **kwargs):
        kwargs.setdefault('size_hint_y', None)
        kwargs.setdefault('height', dp(6))
        super().__init__(**kwargs)
        self.done, self.total = done, total
        self.bind(pos=self._draw, size=self._draw)
        self._draw()

    def _draw(self, *_):
        from kivy.graphics import Color, Rectangle
        self.canvas.clear()
        if self.total <= 0:
            return
        count = min(self.total, 20)
        filled = count * self.done / self.total
        gap = dp(2)
        width = max(1, (self.width - gap * (count - 1)) / count)
        with self.canvas:
            Color(*theme.METAL_DARK)
            for index in range(count):
                Rectangle(pos=(self.x + index * (width + gap), self.y), size=(width, self.height))
            Color(1, 1, 1, 1)
            lens = fx.gradient_texture((.55, 1, .76, 1), theme.LED_GREEN)
            for index in range(count):
                if index >= filled:
                    break
                Rectangle(pos=(self.x + index * (width + gap), self.y),
                          size=(width * min(1, filled - index), self.height), texture=lens)


class Toast(Label):
    """Floating one-line notice above the input area; never takes touches."""

    def __init__(self, **kwargs):
        super().__init__(color=TEXT, halign='center', valign='middle', size_hint=(None, None),
                         padding=(dp(14), dp(8)), opacity=0, **kwargs)
        surface(self, theme.PANEL_RAISED)
        fx.surface(self, 'glass', CYAN, cut=6)
        self._hide = None

    def show(self, text, anchor=None):
        from kivy.core.window import Window
        warn = any(word in text for word in ('失败', '错误', '无法', '不可用'))
        self.color = theme.VFD_ORANGE if warn else TEXT
        self.font_size = dp(13) * appearance.font_scale
        self.text = text
        limit = min(Window.width - dp(32), dp(420))
        self.text_size = (None, None)
        self.texture_update()
        if self.texture_size[0] > limit:
            self.text_size = (limit, None)
            self.texture_update()
        self.size = self.texture_size
        if self.parent is not None:
            self.parent.remove_widget(self)  # re-add so it stays above newer popups
        Window.add_widget(self)
        bottom = dp(96)
        if anchor is not None and anchor.get_root_window() is not None:
            bottom = anchor.to_window(anchor.x, anchor.top)[1] + dp(8)
        self.center_x = Window.width / 2
        target = min(bottom, Window.height - self.height - dp(8))
        Animation.cancel_all(self, 'opacity', 'y')
        self.y = target - (dp(8) if appearance.enhanced and self.opacity < .5 else 0)
        Animation(opacity=1, y=target, duration=.18, t='out_cubic').start(self)
        if self._hide is not None:
            self._hide.cancel()
        self._hide = Clock.schedule_once(self._fade, min(5, 2.6 + .04 * len(text)))

    def _fade(self, *_):
        fade = Animation(opacity=0, duration=.2, t='in_quad')
        fade.bind(on_complete=self._detach)
        fade.start(self)

    def _detach(self, *_):
        if self.opacity == 0 and self.parent is not None:
            self.parent.remove_widget(self)

    def close(self):
        if self._hide is not None:
            self._hide.cancel()
        Animation.cancel_all(self)
        if self.parent is not None:
            self.parent.remove_widget(self)


def divider(height=dp(9)):
    """Thin hairline used to separate groups inside menus and panels."""
    from kivy.graphics import Color, Rectangle
    item = Widget(size_hint_y=None, height=height)
    with item.canvas:
        Color(*theme.HAIRLINE)
        line = Rectangle()

    def place(*_):
        line.pos = (item.x + dp(4), item.center_y)
        line.size = (max(0, item.width - dp(8)), dp(1))
    item.bind(pos=place, size=place)
    return item


class EmptyState(BoxLayout):
    """Standby screen for a conversation without messages; hosts the shortcut row."""

    def __init__(self, shortcuts, configured, **kwargs):
        super().__init__(orientation='vertical', size_hint_y=None, spacing=dp(6),
                         padding=[dp(8), dp(64), dp(8), dp(8)], **kwargs)
        self.bind(minimum_height=self.setter('height'))
        scale = appearance.font_scale

        def line(text, color, size):
            item = Label(text=text, color=color, font_size=dp(size) * scale,
                         size_hint_y=None, halign='center', valign='middle')
            item.bind(width=lambda w, width: setattr(w, 'text_size', (max(1, width), None)),
                      texture_size=lambda w, size: setattr(w, 'height', size[1] + dp(4)))
            return item

        from pathlib import Path
        from kivy.uix.image import Image
        emblem = Path(__file__).resolve().parents[1] / 'assets/brand/badge.png'
        self.add_widget(Image(source=str(emblem), size_hint_y=None, height=dp(60)))
        self.add_widget(line('S T A N D B Y', theme.VFD_ORANGE, 11))
        self.add_widget(line('今天想聊点什么？', TEXT, 20))
        self.add_widget(line('可以分享日常、提问，或发送一张图片。', theme.TEXT_SECONDARY, 13))
        if not configured:
            self.add_widget(line('首次使用：工作台 → 设置与数据 → 模型接口与外观，填写 API', theme.VFD_ORANGE, 12))
        self.add_widget(Widget(size_hint_y=None, height=dp(10)))
        if shortcuts.parent is not None:
            shortcuts.parent.remove_widget(shortcuts)
        self.add_widget(shortcuts)
        self.bind(width=self._fit_shortcuts)
        self._fit_shortcuts()

    def _fit_shortcuts(self, *_):
        if not self.children or not isinstance(self.children[0], BoxLayout):
            return  # Shortcut row has moved to the next empty conversation.
        shortcuts = self.children[0]
        stacked = self.width < dp(232) * appearance.font_scale + dp(40)
        shortcuts.orientation = 'vertical' if stacked else 'horizontal'
        shortcuts.height = dp(148 if stacked else 48)


def label(text, **kwargs):
    item = Label(text=text, color=TEXT, font_size=dp(14) * appearance.font_scale, halign="left", valign="middle", **kwargs)
    item.bind(size=lambda w, s: setattr(w, "text_size", (s[0], None)))
    return item


# Popup size tiers: small dialogs fit their content, forms and lists use fixed shares.
POPUP_FORM = (.92, .65)
POPUP_LARGE = (.94, .86)


def message(text, **kwargs):
    """Wrapped label whose height follows its text, for content-sized dialogs."""
    item = label(text, size_hint_y=None, **kwargs)
    item.bind(texture_size=lambda w, s: setattr(w, 'height', s[1] + dp(12)))
    return item


def fit_popup(popup, body, limit=.85):
    """Small tier: .86 wide, height = title chrome + content (children need fixed heights)."""
    from kivy.core.window import Window
    popup.size_hint = (.86, None)
    popup.height = min(Window.height * limit, dp(220))

    def fit(*_):
        chrome = popup.height - body.height
        popup.height = min(Window.height * limit, chrome + body.minimum_height)

    trigger = Clock.create_trigger(fit)
    body.bind(height=trigger, minimum_height=trigger)
    return popup


def field(text="", **kwargs):
    return TextInput(text=text, foreground_color=TEXT, background_normal="", background_active="",
                     background_color=theme.DISPLAY_GLASS, hint_text_color=theme.TEXT_MUTED,
                     cursor_color=CYAN, padding=[dp(10), dp(10)], font_size=dp(15) * appearance.font_scale, **kwargs)
