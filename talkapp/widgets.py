"""Shared chat controls: flat panel buttons, wrapped labels and glass text fields."""
from kivy.metrics import dp
from kivy.uix.button import Button
from kivy.uix.label import Label
from kivy.uix.textinput import TextInput

from . import theme
from utils.appearance import state as appearance

BG = theme.PANEL_RAISED
CYAN = theme.VFD_CYAN
TEXT = theme.TEXT_PRIMARY


def button(text, callback, accent=False, **kwargs):
    item = Button(text=text, background_normal="", background_color=CYAN if accent else BG,
                  color=theme.CHASSIS if accent else TEXT, font_size=dp(14) * appearance.font_scale, **kwargs)
    item.bind(on_release=lambda *_: callback())
    return item


def label(text, **kwargs):
    item = Label(text=text, color=TEXT, font_size=dp(14) * appearance.font_scale, halign="left", valign="middle", **kwargs)
    item.bind(size=lambda w, s: setattr(w, "text_size", (s[0], None)))
    return item


def field(text="", **kwargs):
    return TextInput(text=text, foreground_color=TEXT, background_normal="", background_active="",
                     background_color=theme.DISPLAY_GLASS, hint_text_color=theme.TEXT_MUTED,
                     cursor_color=CYAN, padding=[dp(10), dp(10)], font_size=dp(15) * appearance.font_scale, **kwargs)
