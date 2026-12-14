"""Shared controls. Animate paint properties only, never layout or hit targets."""
from kivy.animation import Animation
from kivy.lang import Builder
from utils.appearance import state


def transition(widget, prop, active):
    Animation.cancel_all(widget, prop)
    if not state.enhanced or not widget.parent:
        setattr(widget, prop, 0.)
        return
    Animation(**{prop: float(active)}, duration=.075 if active else .18, t='out_cubic').start(widget)


SKIN_KV = """
#:import fx utils.fx
#:import theme config.theme
#:import appearance utils.appearance.state
#:import transition utils.skin.transition

# Replace Kivy's button canvas so the label (including markup) is drawn once.
<-Button,-ToggleButton>:
    key_depth: 0.0
    satin: appearance.enhanced and not self.background_normal and self.background_color[3] > .01
    on_state: transition(self, 'key_depth', self.state == 'down') if not self.background_normal else None
    canvas:
        Color:
            rgba: (0, 0, 0, .46 * (1 - self.key_depth) if self.satin else 0)
        RoundedRectangle:
            pos: self.x, self.y - dp(1.5)
            size: self.size
            radius: [dp(3)]
        Color:
            rgba: (0, 0, 0, 0) if self.satin else self.background_color
        BorderImage:
            pos: self.x, self.y - dp(1) * self.key_depth
            size: self.size
            border: self.border
            source: (self.background_disabled_normal if self.state == 'normal' else self.background_disabled_down) if self.disabled else (self.background_normal if self.state == 'normal' else self.background_down)
        Color:
            rgba: 1, 1, 1, 1 if self.satin else 0
        BorderImage:
            pos: self.x, self.y - dp(1) * self.key_depth
            size: self.size
            border: 3, 3, 3, 3
            texture: fx.key_texture(self.background_color, self.state == 'down', self.disabled, border=3, size=24) if self.satin else None
        Color:
            rgba: (*theme.VFD_CYAN[:3], .12 * self.key_depth if not self.background_normal else 0)
        RoundedRectangle:
            pos: self.pos
            size: self.size
            radius: [dp(3)]
        Color:
            rgba: 1, 1, 1, 1
        Rectangle:
            texture: self.texture
            size: self.texture_size
            pos: int(self.center_x - self.texture_size[0] / 2.), int(self.center_y - self.texture_size[1] / 2. - dp(1) * self.key_depth)

<TextInput>:
    focus_light: 0.0
    on_focus: transition(self, 'focus_light', self.focus) if not self.readonly else None
    canvas.after:
        Color:
            rgba: (theme.VFD_CYAN if self.focus else theme.BORDER_DIM) if appearance.enhanced and not self.readonly and self.background_color[3] else (0, 0, 0, 0)
        Line:
            rectangle: self.x, self.y, self.width, self.height
            width: dp(.55)
        Color:
            rgba: (*theme.VFD_CYAN[:3], .85 * self.focus_light if appearance.enhanced else 0)
        Rectangle:
            pos: self.center_x - self.width * self.focus_light / 2, self.y
            size: self.width * self.focus_light, dp(1.5)

<Popup>:
    background: ''
    background_color: theme.PANEL
    overlay_color: theme.OVERLAY
    title_color: theme.VFD_CYAN
    title_size: dp(16)
    separator_color: theme.VFD_CYAN_DIM
    separator_height: dp(1)
    opacity: 1 - (1 - self._anim_alpha)**3 if appearance.enhanced else 1
    canvas.after:
        Color:
            rgba: theme.METAL
        Line:
            rectangle: self.x, self.y, self.width, self.height
            width: dp(.55)
        Color:
            rgba: theme.BEVEL_LIGHT
        Rectangle:
            pos: self.x, self.top - dp(1)
            size: self.width, dp(1)
        Color:
            rgba: theme.VFD_CYAN
        Rectangle:
            pos: self.x + dp(12), self.top - dp(1.5)
            size: min(dp(46), self.width * .2) * self._anim_alpha, dp(1.5)

<-ProgressBar>:
    canvas:
        Color:
            rgba: theme.METAL_DARK
        Rectangle:
            pos: self.x, self.center_y - dp(2)
            size: self.width, dp(4)
        Color:
            rgba: theme.VFD_CYAN
        Rectangle:
            pos: self.x, self.center_y - dp(2)
            size: self.width * self.value_normalized, dp(4)

<ScrollView>:
    bar_color: (*theme.VFD_CYAN[:3], .45)
    bar_width: dp(3) if appearance.enhanced else dp(2)
"""


_loaded = False


def load_skin():
    global _loaded
    if not _loaded:
        Builder.load_string(SKIN_KV)
        _loaded = True
