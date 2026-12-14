"""Original fitness AI panel geometry, colors and selectable message bubbles."""
from kivy.clock import Clock
from kivy.graphics import Color, Rectangle
from kivy.metrics import dp
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.label import Label
from kivy.uix.textinput import TextInput
from . import theme
from utils import fx
from utils.appearance import state as appearance


class DisplayTextInput(TextInput):
    """Text display with no selection or clipboard gestures; parent handles scrolling."""

    def __init__(self, **kwargs):
        super().__init__(readonly=True, is_focusable=False, use_bubble=False, use_handles=False, **kwargs)

    def on_touch_down(self, touch):
        return False


def surface(widget, color, edge=None, top=False):
    with widget.canvas.before:
        Color(*color)
        rect = Rectangle(pos=widget.pos, size=widget.size)
        if edge:
            Color(*edge)
            line = Rectangle()
    def update(*_):
        rect.pos, rect.size = widget.pos, widget.size
        if edge:
            line.pos = (widget.x, widget.top - dp(1) if top else widget.y)
            line.size = (widget.width, dp(1))
    widget.bind(pos=update, size=update)
    update()


class Bubble(BoxLayout):
    def __init__(self, kind, text, **kwargs):
        bg, fg = (theme.VFD_BLUE, theme.CHASSIS) if kind == "user" else (theme.DISPLAY_GLASS, theme.TEXT_PRIMARY)
        self.kind = kind
        super().__init__(orientation="vertical", size_hint_y=None,
                         padding=[dp(12), dp(8)], spacing=dp(2), **kwargs)
        self.bind(minimum_height=self.setter("height"))
        with self.canvas.before:
            self.base_color = Color(*bg)
            base = Rectangle()
        fx.surface(self, 'glass', theme.VFD_BLUE if kind == 'user' else theme.VFD_CYAN, cut=8)
        with self.canvas.before:
            Color(*(theme.VFD_BLUE if kind == 'user' else theme.BORDER_DIM))
            edge = Rectangle(pos=self.pos, size=(dp(2), self.height))

        def place_edge(*_):
            # User signal enters from the right, AI data from the left.
            base.pos, base.size = self.pos, self.size
            edge.pos = (self.x + self.width - dp(2) if kind == 'user' else self.x, self.y + self.height - dp(27))
            edge.size = (dp(2), dp(14))
        self.bind(pos=place_edge, size=place_edge)
        place_edge()
        self.wide = False
        self._host = None
        if kind == 'user':
            # Right-aligned, sized to the text, at most 82% of the list width.
            self.size_hint_x = None
            self.pos_hint = {'right': 1}
        source = Label(text="LOCAL TX" if kind == "user" else "AI DATA RX",
                              color=theme.CHASSIS if kind == "user" else theme.VFD_CYAN,
                              font_size=dp(9), size_hint_y=None, height=dp(12),
                              halign="left", valign="middle")
        self.add_widget(source)
        self.source_label = source
        self.content = DisplayTextInput(text=text, font_size=dp(15) * appearance.font_scale, foreground_color=fg,
                                 background_normal="", background_active="", background_color=(0, 0, 0, 0),
                                 cursor_color=(0, 0, 0, 0), padding=[dp(2), dp(2)], size_hint_y=None,
                                 line_spacing=dp(4) * appearance.font_scale)
        def resize(*_):
            Clock.schedule_once(lambda _: setattr(self.content, "height", max(dp(28),
                self.content.minimum_height + dp(2))))
        self.content.bind(width=resize, text=resize)
        self.add_widget(self.content)
        # Kivy weakly binds instance methods. A closure here retained every
        # discarded user bubble via the global appearance singleton.
        appearance.bind(enhanced=self.update_theme)
        self.update_theme()
        resize()
        if kind == 'user':
            self.content.bind(text=self.fit_width)

    def on_parent(self, _widget, parent):
        if self.kind != 'user':
            return
        # Bound methods are weak references in Kivy, so discarded bubbles are still collected.
        if self._host is not None:
            self._host.unbind(width=self.fit_width)
        self._host = parent
        if parent is not None:
            parent.bind(width=self.fit_width)
            self.fit_width()

    def fit_width(self, *_):
        host = self._host
        if self.kind != 'user' or host is None:
            return
        padding = getattr(host, 'padding', (0, 0, 0, 0))
        inner = host.width - (padding[0] + padding[2] if len(padding) == 4 else 0)
        floor = dp(160) * max(1, appearance.font_scale)
        limit = max(floor, inner * .82)
        if self.wide:
            self.width = limit
            return
        from kivy.core.text import Label as CoreLabel
        measure = CoreLabel(font_name=self.content.font_name, font_size=self.content.font_size)
        widest = 0
        for line in self.content.text.splitlines()[:40]:
            widest = max(widest, measure.get_extents(line)[0])
            if widest >= limit:
                break
        self.width = min(limit, max(floor, widest + dp(34)))

    def update_theme(self, *_):
        if self.kind == 'user':
            self.content.foreground_color = theme.TEXT_PRIMARY if appearance.enhanced else theme.CHASSIS
            self.source_label.color = theme.VFD_BLUE if appearance.enhanced else theme.CHASSIS
