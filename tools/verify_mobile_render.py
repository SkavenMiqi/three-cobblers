"""Mobile layout and long-chat rendering checks with isolated data and no network."""
import os
import sys
import tempfile
import time
import gc
import weakref
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

with tempfile.TemporaryDirectory() as folder:
    os.environ['TALKAPP_DATA_DIR'] = folder
    from main import register_font
    register_font()
    from utils.skin import load_skin
    load_skin()
    from talkapp.ui import ChatView
    from talkapp.legacy_widgets import Bubble
    from talkapp.markdown_view import MarkdownView
    from kivy.clock import Clock
    from kivy.core.window import Window
    from kivy.uix.image import Image
    from kivy.uix.popup import Popup
    from kivy.uix.scrollview import ScrollView

    # Render each symbol on its own: surrounding text would hide an empty glyph.
    for symbol in '−∿⎓⏚↔⇒⇌∉∅⊂∛∂∇₂':
        for markup in (symbol, f'**{symbol}**', f'`{symbol}`'):
            label = MarkdownView(markup).children[0]
            label.texture_update()
            assert label.texture and any(label.texture.pixels[3::4]), f'missing glyph: {markup}'

    link = MarkdownView('[接地 ⏚](https://example.org/⏚)').children[0]
    assert '[ref=https://example.org/⏚]' in link.text, 'font fallback changed the link target'

    with patch('talkapp.ui.Speaker'), patch('talkapp.ui.BackupService'):
        view = ChatView()
        Window.size = (360, 760)
        view.conversation_menu()
        for _ in range(10):
            Clock.tick()
            Clock.tick_draw()
        popup = next(widget for widget in Window.children if isinstance(widget, Popup))
        scroll = next(widget for widget in popup.walk() if isinstance(widget, ScrollView))
        assert scroll.height >= scroll.children[0].height - .01, 'workbench buttons are clipped'
        popup.dismiss(animation=False)
        parent = None
        for index in range(120):
            parent = view.history.append(view.chat_id, 'user' if index % 2 == 0 else 'assistant',
                                         'long chat message ' * 12, parent=parent)
        start = time.perf_counter()
        view.render()
        count = sum(isinstance(child, Bubble) for child in view.messages.children)
        print('render seconds:', round(time.perf_counter() - start, 3), 'bubbles:', count)
        assert count <= 30, f'long chat created {count} bubbles'
        discarded = [weakref.ref(child) for child in view.messages.children if isinstance(child, Bubble)]
        view.render(focus_id=parent - 80)
        assert sum(isinstance(child, Bubble) for child in view.messages.children) <= 30
        view.jump_bottom()
        assert view.visible_message_ids[-1] == parent
        for _ in range(3):
            Clock.tick()
        gc.collect()
        assert not any(ref() for ref in discarded), 'discarded bubbles are still retained'
        before = tuple(view.messages.children)
        view.resume()
        assert tuple(view.messages.children) == before, 'resume rebuilt the message list'

        question = view.history.append(view.chat_id, 'user', '明白，下一步', parent=parent)
        source = ('{"components":[{"type":"power","at":[0,0]},'
                  '{"type":"resistor","at":[0,0],"to":[3,0],"label":"750 Ω"},'
                  '{"type":"led","at":[3,0],"to":[6,0]},{"type":"ground","at":[6,0]}]}')
        original = '限流电路\n\n' + source
        reply = view.history.append(view.chat_id, 'assistant', original, parent=question)
        with patch.object(view, 'model_call', side_effect=AssertionError('history called the model')):
            view.render()
            bubble = next(widget for widget in view.messages.children if isinstance(widget, Bubble))
            deadline = time.monotonic() + 3
            while not any(isinstance(widget, Image) for widget in bubble.walk()) and time.monotonic() < deadline:
                Clock.tick()
            assert any(isinstance(widget, Image) for widget in bubble.walk()), 'saved diagram did not render'
            next(widget for widget in bubble.walk() if getattr(widget, 'text', None) == '源码').dispatch('on_release')
            assert any(getattr(widget, 'text', None) == source for widget in bubble.walk()), 'diagram source is unavailable'
            assert not any(isinstance(widget, Image) for widget in bubble.walk())
            next(widget for widget in bubble.walk() if getattr(widget, 'text', None) == '图').dispatch('on_release')
            assert any(isinstance(widget, Image) for widget in bubble.walk())
        assert view.history.node(reply)['text'] == original
        with view.history.db:
            view.history.db.execute('UPDATE messages SET created=? WHERE id=?', ('2026-12-08 12:00:00', question))
            view.history.db.execute('UPDATE messages SET created=? WHERE id=?', ('2026-12-08 12:02:00', reply))
        with patch.object(view, 'android', True), patch.object(view, 'harness_reports',
                return_value=[('completed', '电脑已完成', '2026-12-08 12:01:00')]):
            view.render(page_start=120)
            widgets = list(reversed(view.messages.children))
            report = next(widget for widget in widgets if any(getattr(child, 'text', '') == '电脑已完成' for child in widget.children))
            bubbles = [widget for widget in widgets if isinstance(widget, Bubble)]
            assert widgets.index(bubbles[0]) < widgets.index(report) < widgets.index(bubbles[1])
        view.shutdown()
    print('mobile render checks passed')
