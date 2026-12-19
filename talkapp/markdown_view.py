"""Lightweight mobile Markdown blocks: text, lists, tables, fenced code and links."""
import re
import webbrowser
from functools import lru_cache
from itertools import groupby
from pathlib import Path

from kivy.metrics import dp
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.label import Label
from kivy.uix.gridlayout import GridLayout
from kivy.uix.codeinput import CodeInput
from kivy.utils import escape_markup, platform
from PIL import ImageFont

from . import theme
from .legacy_widgets import DisplayTextInput
from utils.appearance import state as appearance


@lru_cache(maxsize=1)
def _glyph_fonts():
    directory = Path(__file__).resolve().parents[1] / 'assets/fonts'
    fonts = (ImageFont.truetype(str(directory / name), 24)
             for name in ('roboto_regular.ttf', 'symbols.ttf'))
    # U+0378 is unassigned and renders using each font's missing-glyph slot.
    return tuple((font, bytes(font.getmask('\u0378'))) for font in fonts)


@lru_cache(maxsize=8192)
def _needs_symbol_font(char):
    if char.isascii() or char.isspace():
        return False
    (body, body_missing), (symbols, symbols_missing) = _glyph_fonts()
    glyph = body.getmask(char)
    if glyph.getbbox() and bytes(glyph) != body_missing:
        return False
    glyph = symbols.getmask(char)
    return bool(glyph.getbbox()) and bytes(glyph) != symbols_missing


_MATH_SYMBOLS = {
    'alpha': 'α', 'beta': 'β', 'gamma': 'γ', 'delta': 'δ', 'Delta': 'Δ', 'theta': 'θ',
    'mu': 'μ', 'pi': 'π', 'omega': 'ω', 'Omega': 'Ω', 'tau': 'τ', 'phi': 'φ',
    'times': '×', 'cdot': '·', 'approx': '≈', 'pm': '±', 'leq': '≤', 'geq': '≥',
    'neq': '≠', 'rightarrow': '→', 'infty': '∞',
}
_SUB_LETTERS = str.maketrans('ᵢᵣᵤᵥᵦᵧᵨᵩᵪ', 'iruvβγρφχ')


def _script(operator, value):
    tag = 'sub' if operator == '_' else 'sup'
    return f'[{tag}]{value}[/{tag}]'


def _math_text(text):
    # The input is already escaped. Keep code, filenames and link targets literal.
    def formula(match):
        body = next(group for group in match.groups() if group is not None)
        if match[0].startswith('$') and re.search(r'[\u4e00-\u9fff]', body) and not re.search(r'[_^\\]', body):
            return match[0]
        body = re.sub(r'\\([A-Za-z]+)', lambda m: _MATH_SYMBOLS.get(m[1], m[0]), body)
        body = re.sub(r'\\(?:mathrm|text|mathit)\{([^{}]+)\}', r'\1', body)
        if '\\' in body.replace(r'\_', ''):
            return match[0]  # Unsupported LaTeX: preserve the expression intact.
        return re.sub(r'([_^])(?:\{([^{}]+)\}|([a-zA-Z0-9α-ωΑ-Ω]))',
                      lambda m: _script(m[1], m[2] or m[3]), body.replace(r'\_', '_'))

    text = re.sub(r'\\\((.+?)\\\)|\\&bl;(.+?)\\&br;|\$\$(.+?)\$\$|(?<!\$)\$(?!\s)([^$]+?)(?<!\s)\$(?![\d$])',
                  formula, text)
    text = re.sub(r'(?<=[a-zA-Z0-9α-ωΑ-Ω])\\?([_^])\{([a-zA-Z0-9α-ωΑ-Ω+−-]+)\}',
                  lambda m: _script(m[1], m[2]), text)
    text = re.sub(r'(?<![a-zA-Z0-9_./])([hHIVURCLPQivurg])\\?_([a-zA-Z0-9]{1,4})(?![a-zA-Z0-9_]|\.[a-zA-Z])',
                  lambda m: m[1] + _script('_', m[2]), text)
    return re.sub('[ᵢᵣᵤᵥᵦᵧᵨᵩᵪ]+', lambda m: _script('_', m[0].translate(_SUB_LETTERS)), text)


def inline(text):
    text = escape_markup(text)
    # Preserve escaped user markup: only our generated tags are interpreted.
    text = re.sub(r'\*\*(.+?)\*\*', r'[b]\1[/b]', text)
    text = re.sub(r'&bl;([^\n]+?)&br;\((?:<(https?://[^\s<>]+)>|(https?://[^\s)]+))\)',
                  lambda match: f'[ref={match[2] or match[3]}][color=33ccff]{match[1]}[/color][/ref]', text)
    chunks = re.split(r'(`[^`]+`|\[[^\]]*\]|https?://[^\s\[]+)', text)
    for i, chunk in enumerate(chunks):
        if i % 2 == 0:
            chunks[i] = _math_text(chunk)
        elif chunk.startswith('`'):
            chunks[i] = f'[color=33ccff]{chunk[1:-1]}[/color]'
    text = ''.join(chunks)
    # Split out generated tags so only visible text is checked, never link targets.
    parts = re.split(r'(\[[^\]]*\])', text)
    for index in range(0, len(parts), 2):
        runs = ((fallback, ''.join(chars)) for fallback, chars in
                groupby(parts[index], key=_needs_symbol_font))
        parts[index] = ''.join(f'[font=Symbols]{run}[/font]' if fallback else run
                               for fallback, run in runs)
    return ''.join(parts)


def blocks(text):
    result = []
    # Fences need stateful handling; unmatched fence is still displayed as code.
    kind, buffer, language = 'text', [], ''
    for line in text.splitlines():
        if line.startswith('```'):
            if kind == 'text':
                if buffer:
                    result.append(('text', '\n'.join(buffer), ''))
                kind, buffer, language = 'code', [], line[3:].strip()
            else:
                result.append(('code', '\n'.join(buffer), language))
                kind, buffer, language = 'text', [], ''
        else:
            buffer.append(line)
    if buffer:
        result.append((kind, '\n'.join(buffer), language))
    return result


class DisplayCodeInput(DisplayTextInput, CodeInput):
    pass


class MarkdownView(BoxLayout):
    def __init__(self, text='', **kwargs):
        super().__init__(orientation='vertical', size_hint_y=None, spacing=dp(6), **kwargs)
        self.bind(minimum_height=self.setter('height'))
        for kind, value, language in blocks(text):
            if platform == 'android' and kind == 'code' and language.lower() in ('math', 'latex', 'tex') and len(value) <= 12000:
                from .formulas import Formula
                self.add_widget(Formula(value.strip()))
                continue
            if kind == 'code':
                header = Label(text=language or '代码', size_hint_y=None, height=dp(28),
                               font_size=dp(11), color=theme.VFD_CYAN)
                self.add_widget(header)
                self.add_raw(value, language)
            else:
                self.add_text(value)

    def add_raw(self, text, language=''):
        from pygments.lexers import get_lexer_by_name, TextLexer
        from pygments.util import ClassNotFound
        try:
            lexer = get_lexer_by_name(language or 'text')
        except ClassNotFound:
            lexer = TextLexer()
        view = DisplayCodeInput(text=text, lexer=lexer, style_name='monokai', size_hint_y=None, font_size=dp(14) * appearance.font_scale,
                         background_normal='', background_active='', background_color=theme.DISPLAY_GLASS,
                         foreground_color=theme.TEXT_PRIMARY, padding=[dp(8), dp(6)])
        def resize(*_):
            view.height = max(dp(32), len(view._lines) * view.line_height + dp(14))
        view.bind(width=resize, text=resize)
        from kivy.clock import Clock
        Clock.schedule_once(lambda _: resize())
        self.add_widget(view)

    def add_text(self, text):
        lines = text.splitlines()
        table_start = next((i for i in range(len(lines) - 1) if '|' in lines[i] and
                            re.fullmatch(r'\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)*\|?\s*',
                                         lines[i + 1])), None)
        if table_start is not None:
            end = table_start + 2
            while end < len(lines) and '|' in lines[end] and lines[end].strip():
                end += 1
            if table_start:
                self.add_text('\n'.join(lines[:table_start]))
            rows = [line.strip().strip('|').split('|') for line in
                    [lines[table_start]] + lines[table_start + 2:end]]
            columns = len(rows[0])
            grid = GridLayout(cols=columns, size_hint_y=None, spacing=dp(3))
            grid.bind(minimum_height=grid.setter('height'))
            for index, row in enumerate(rows):
                for cell in (row + [''] * columns)[:columns]:
                    if platform == 'android' and ('\\' in cell or '$' in cell):
                        grid.add_widget(MarkdownView(cell.strip()))
                        continue
                    value = Label(text=inline(cell.strip()), markup=True, bold=index == 0,
                                  size_hint_y=None, halign='left', valign='top', font_size=dp(14) * appearance.font_scale,
                                  color=theme.VFD_CYAN if index == 0 else theme.TEXT_PRIMARY)
                    value.bind(width=lambda w, size: setattr(w, 'text_size', (size, None)),
                               texture_size=lambda w, size: setattr(w, 'height', size[1] + dp(10)))
                    grid.add_widget(value)
            self.add_widget(grid)
            if end < len(lines):
                self.add_text('\n'.join(lines[end:]))
            return
        if platform == 'android' and ('\\' in text or '$' in text):
            from .formulas import Formula, segments
            for math, part in segments(text):
                if math:
                    self.add_widget(Formula(part))
                else:
                    self.add_lines(part.splitlines())
            return
        self.add_lines(lines)

    def add_lines(self, lines):
        rendered = []
        for line in lines:
            heading = re.match(r'^(#{1,6})\s+(.+)', line)
            if heading:
                size = 21 if len(heading[1]) == 1 else 17
                rendered.append(f'[size={int(dp(size) * appearance.font_scale)}][b]{inline(heading[2])}[/b][/size]')
            elif line.startswith('> '):
                rendered.append('[color=aaaaaa]│ ' + inline(line[2:]) + '[/color]')
            elif item := re.match(r'^([ \t]*)[-*+][ \t]+(.*)$', line):
                indent, content = item.groups()
                rendered.append(indent.expandtabs(4) + '- ' + inline(content))
            else:
                rendered.append(inline(line))
        # Tables retain rows/columns as wrapped text; wide cells remain readable on phones.
        view = Label(text='\n'.join(rendered), markup=True, size_hint_y=None, halign='left', valign='top',
                     color=theme.TEXT_PRIMARY, line_height=1.24, font_size=dp(15) * appearance.font_scale)
        view.bind(width=lambda w, width: setattr(w, 'text_size', (max(dp(20), width), None)),
                  texture_size=lambda w, size: setattr(w, 'height', size[1] + dp(8)))
        view.bind(on_ref_press=lambda _, url: webbrowser.open(url) if url.startswith(('https://', 'http://')) else None)
        self.add_widget(view)
