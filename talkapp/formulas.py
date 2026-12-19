"""Offline display math for Android chat. Keep original messages as the source of truth."""
import base64
import io
import json
import re
from collections import OrderedDict
from pathlib import Path
from weakref import ref

from kivy.clock import Clock
from kivy.core.image import Image as CoreImage
from kivy.metrics import dp
from kivy.uix.image import Image
from kivy.uix.label import Label
from kivy.uix.scrollview import ScrollView

from . import theme
from utils.appearance import state as appearance


_TOKENS = re.compile(
    r'(?P<literal>`[^`\n]+`|https?://[^\s]+)|'
    r'\\\[(?P<bracket>.+?)\\\]|\$\$(?P<double>.+?)\$\$|'
    r'\\\((?P<round>.+?)\\\)|(?<![\\$])\$(?![\s$])(?P<single>[^$\n]+?)(?<!\s)\$(?![\d$])|'
    r'(?P<env>\\begin\{(?P<name>align\*?|equation\*?|gather\*?|aligned|cases|[bpvBV]?matrix)\}.+?\\end\{(?P=name)\})|'
    r'(?P<chem>\\(?:ce|pu)\{(?:[^{}]|\{[^{}]*\})+\})',
    re.S)


def segments(text):
    """Keep simple symbols in the text baseline; give stacked notation its own row."""
    start = 0
    for match in _TOKENS.finditer(text):
        if match['literal']:
            continue
        tex = match['env'] or match['chem'] or match['bracket'] or match['double'] or match['round'] or match['single']
        if match['single'] and re.search(r'[\u4e00-\u9fff]', tex) and not re.search(r'[_^\\]', tex):
            continue
        if match['round'] or match['single']:
            from .markdown_view import _MATH_SYMBOLS
            simple = re.sub(r'\\([A-Za-z]+)', lambda m: _MATH_SYMBOLS.get(m[1], m[0]), tex)
            if not re.search(r'\\|[_^](?!\{)|\}\s*[_^]|\{[^{}]*\{|\n', simple):
                continue
        tex = tex.strip()
        if not tex or len(tex) > 12000:
            continue
        left, right = match.span()
        if text[max(0, left-2):left] == '**' and text[right:right+2] == '**':
            left -= 2
            right += 2
        if text[start:left].strip():
            yield False, text[start:left].strip('\n')
        yield True, tex
        start = right
    if text[start:].strip():
        yield False, text[start:].strip('\n')


def document():
    folder = Path(__file__).resolve().parents[1] / 'assets/mathjax'
    return ('<!DOCTYPE html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" '
            'content="default-src \'none\'; script-src \'unsafe-inline\'; style-src \'unsafe-inline\'; img-src data:">' +
            ''.join('<script>' + (folder / name).read_text('utf8') + '</script>'
                    for name in ('render.js', 'tex-svg-full.js')))


class _Renderer:
    """One detached WebView for the entire app. Never load chat HTML into it."""
    web = callback = current = None

    def __init__(self):
        self.queue = OrderedDict()
        self.cache = OrderedDict()

    def submit(self, tex, widget):
        if tex in self.cache:
            self.cache.move_to_end(tex)
            widget.display(*self.cache[tex])
            return
        self.queue.setdefault(tex, []).append(ref(widget))
        if self.current is None:
            self.next()

    def next(self, *_):
        if self.current is not None or not self.queue:
            return
        self.current = next(iter(self.queue))
        self.attempts = 0
        self.poll()

    def poll(self, *_):
        from android.runnable import run_on_ui_thread
        from jnius import PythonJavaClass, java_method, autoclass

        class Callback(PythonJavaClass):
            __javainterfaces__ = ['android/webkit/ValueCallback']

            @java_method('(Ljava/lang/Object;)V')
            def onReceiveValue(cb, value):
                raw = value if isinstance(value, str) else str(autoclass('java.lang.String').valueOf(value)) if value else 'null'
                Clock.schedule_once(lambda _: self.receive(raw))

        @run_on_ui_thread
        def evaluate():
            try:
                if self.web is None:
                    web = autoclass('android.webkit.WebView')(autoclass('org.kivy.android.PythonActivity').mActivity)
                    options = web.getSettings()
                    options.setAllowFileAccess(False)
                    options.setAllowContentAccess(False)
                    options.setBlockNetworkLoads(True)
                    options.setJavaScriptEnabled(True)
                    web.loadDataWithBaseURL('https://math.invalid/', document(), 'text/html', 'UTF-8', None)
                    self.web = web
                self.callback = Callback()
                script = '''(function(){
                  if (!window.drawFormula || !window.MathJax.startup.promise) return null;
                  if (window.done) { const result=window.done; window.done=null; return result; }
                  if (!window.busy) {
                    window.busy=true;
                    drawFormula(%s).then(v=>window.done=v,()=>window.done=[]).finally(()=>window.busy=false);
                  }
                  return null;
                })()''' % json.dumps(self.current)
                self.web.evaluateJavascript(script, self.callback)
            except Exception:
                from kivy.logger import Logger
                Logger.exception('Formula: WebView unavailable')
                Clock.schedule_once(lambda _: self.receive('[]'))
        evaluate()

    def receive(self, raw):
        try:
            result = json.loads(raw)
            if result is None and self.attempts < 80:
                self.attempts += 1
                Clock.schedule_once(self.poll, .06)
                return
            if result is None:
                self.web = None
            if result:
                w, h, encoded = result
                texture = CoreImage(io.BytesIO(base64.b64decode(encoded)), ext='png', nocache=True).texture
                self.cache[self.current] = w, h, texture
                while sum(t.width*t.height for _, _, t in self.cache.values()) > 4000000 and len(self.cache) > 1:
                    self.cache.popitem(last=False)
                for target in self.queue[self.current]:
                    widget = target()
                    if widget is not None:
                        widget.display(w, h, texture)
        except (ValueError, TypeError, OSError, AttributeError):
            pass  # Keep the readable source in the widget.
        self.queue.pop(self.current)
        self.current = None
        Clock.schedule_once(self.next)


_renderer = _Renderer()


class Formula(ScrollView):
    def __init__(self, tex):
        super().__init__(size_hint_y=None, do_scroll_y=False, bar_width=dp(2))
        self.em = dp(17) * appearance.font_scale
        source = Label(text=tex, font_size=self.em * .85, size_hint=(None, None), color=theme.TEXT_PRIMARY,
                       text_size=(min(dp(800), 2048), None), halign='left')
        source.texture_update()
        source.size = source.texture_size
        self.height = source.height + dp(8)
        self.add_widget(source)
        _renderer.submit(tex, self)

    def display(self, w, h, texture):
        self.clear_widgets()
        self.height = max(dp(30), h * self.em + dp(12))
        image = Image(texture=texture, size_hint=(None, None), height=h * self.em + dp(2), fit_mode='contain')
        def resize(*_):
            image.width = max(self.width, w * self.em + dp(4))
        self.bind(width=resize)
        resize()
        self.add_widget(image)
