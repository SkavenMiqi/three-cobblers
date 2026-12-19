import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from talkapp.client import cached_input_tokens, stream_reply
from talkapp.storage import Config, History
from talkapp import web_tools
from talkapp.text_settings import ReadingConfig
from talkapp.reading import read_document, fetch_page, search_web, select_passages


class ReadingUsageTests(unittest.TestCase):
    def test_science_formula_boundaries(self):
        from talkapp.formulas import segments
        self.assertEqual(list(segments(r'\ce{SO4^{2-}}')), [(True,r'\ce{SO4^{2-}}')])
        for tex in (r'\ce{2H2 + O2 -> 2H2O}', r'\int_0^1 \sqrt{x} dx',
                    r'\begin{pmatrix}a&b\\c&d\end{pmatrix}', r'NPV=\sum_{t=0}^T\frac{C_t}{(1+r)^t}'):
            self.assertEqual(list(segments('例：\\[\n' + tex + '\n\\]。')), [(False,'例：'),(True,tex),(False,'。')])
            self.assertEqual(list(segments('$$' + tex + '$$')), [(True,tex)])
        for literal in (r'`$\sqrt{x}$`', r'价格 $12 和 $30', r'\(h_{fe}\)', r'未完 \[\frac{x}'):
            self.assertEqual(list(segments(literal)), [(False,literal)])

    def test_electronics_subscripts_in_chat_and_annotations(self):
        from talkapp.markdown_view import inline
        self.assertEqual(inline(r'**\(h_{re}v_{ce}\)**'), '[b]h[sub]re[/sub]v[sub]ce[/sub][/b]')
        self.assertEqual(inline(r'h\_fe × v\_ce'), 'h[sub]fe[/sub] × v[sub]ce[/sub]')
        self.assertEqual(inline(r'$I_C = \beta I_B$'), 'I[sub]C[/sub] = β I[sub]B[/sub]')
        self.assertIn('10[sup]-3[/sup]', inline(r'\(10^{-3}\)'))
        self.assertEqual(inline('Vᵢ'), 'V[sub]i[/sub]')
        self.assertEqual(inline(r'h\_{FE}'), 'h[sub]FE[/sub]')
        self.assertEqual(inline('价格$10到$20'), '价格$10到$20')
        for literal in (r'`h_{fe}`', 'sensor_id', 'https://example.org/h_fe', 'V_GS.py', 'h_fe_extra'):
            self.assertNotIn('[sub]', inline(literal))
        self.assertIn('[ref=https://example.org/h_fe]', inline('[参数](https://example.org/h_fe)'))

    def test_search_retry_reuses_recent_topic(self):
        retry = '再搜一次，这次配套了工具'
        rows = [('assistant', '先用 2N7000 做开关练习。', None),
                ('user', '搜一下买哪种比较好', None),
                ('assistant', '推荐 2N7000（TO-92）。', None), ('user', retry, None)]
        query = web_tools.fallback_query(rows)
        self.assertIn('2N7000', query)
        self.assertIn('买哪种比较好', query)
        self.assertNotIn('配套', query)

    def test_exa_anonymous_stream_and_rate_limit_fallback(self):
        url = 'https://www.ti.com/lit/ds/symlink/sn74hc164.pdf'

        def handler(request):
            self.assertEqual(request.url.host, 'mcp.exa.ai')
            self.assertNotIn('authorization', request.headers)
            self.assertEqual(json.loads(request.content)['params']['name'], 'web_search_exa')
            result = {'content': [{'type': 'text', 'text': f'Title: Datasheet\nURL: {url}\nHighlights:\nData'}]}
            return httpx.Response(200, headers={'content-type': 'text/event-stream'},
                                  text='event: message\ndata: ' + json.dumps({'id': 1, 'result': result}) + '\n\n')

        client = httpx.Client(transport=httpx.MockTransport(handler))
        with patch.object(web_tools.httpx, 'Client', return_value=client):
            self.assertEqual(web_tools.search_configured({'query': 'SN74HC164'}, ReadingConfig()),
                             [{'title': 'Datasheet', 'url': url, 'text': 'Data'}])
        payload = {'result': {'_meta': {'ai.exa/rateLimited': True}}}
        client = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload)))
        with patch.object(web_tools.httpx, 'Client', return_value=client), \
                patch.object(web_tools, 'search_parallel', return_value=[]), \
                patch.object(web_tools, 'search', return_value=[]) as fallback:
            self.assertEqual(web_tools.search_configured({'query': 'SN74HC164'}, ReadingConfig()), [])
            fallback.assert_called_once_with({'query': 'SN74HC164'})

    def test_exa_timeout_switches_to_parallel_and_stops_after_results(self):
        url = 'https://www.ti.com/product/SN74HC164'

        def handler(request):
            self.assertEqual(request.url.host, 'search.parallel.ai')
            self.assertNotIn('authorization', request.headers)
            self.assertEqual(json.loads(request.content)['params']['arguments']['search_queries'], ['SN74HC164'])
            result = {'results': [{'url': url, 'title': 'SN74HC164', 'excerpts': ['Official product page']}]}
            return httpx.Response(200, json={'result': {'content': [{'type': 'text', 'text': json.dumps(result)}]}})

        client = httpx.Client(transport=httpx.MockTransport(handler))
        with patch.object(web_tools, 'search_exa', side_effect=httpx.ReadTimeout('timeout')), \
                patch.object(web_tools.httpx, 'Client', return_value=client), \
                patch.object(web_tools, 'search_duckduckgo') as last:
            result, = web_tools.search_configured({'query': 'SN74HC164'}, ReadingConfig())
            self.assertEqual((result['url'], result['text']), (url, 'Official product page'))
            last.assert_not_called()

    def test_photo_links_with_and_without_tavily(self):
        image_page = 'https://commons.wikimedia.org/wiki/File:74HC164_(DIP).jpg'
        image_url = 'https://example.com/74HC164_(DIP).jpg'

        def handler(request):
            if request.method == 'GET':
                self.assertEqual(request.url.host, 'commons.wikimedia.org')
                self.assertNotIn('authorization', request.headers)
                self.assertEqual(request.url.params['gsrsearch'], '74HC164')
                return httpx.Response(200, json={'query': {'pages': [
                    {'title': 'File:74HC164.jpg', 'imageinfo': [{'descriptionurl': image_page, 'mime': 'image/jpeg'}]},
                ]}})
            self.assertEqual(request.url.host, 'api.tavily.com')
            self.assertTrue(json.loads(request.content)['include_images'])
            return httpx.Response(200, json={'results': [], 'images': [
                {'url': image_url}, {'url': image_url}, {'url': 'file:///bad'},
            ]})

        args = {'query': '74HC164', 'kind': 'images'}
        for key, url, kind in [('', image_page, 'image_page'), ('example-key', image_url, 'image')]:
            client = httpx.Client(transport=httpx.MockTransport(handler))
            with patch('talkapp.reading.httpx.Client', return_value=client):
                result, = web_tools.search_configured(args, ReadingConfig(search_key=key))
                self.assertEqual((result['url'], result['kind']), (url, kind))
        from talkapp.markdown_view import inline
        self.assertIn(f'[ref={image_page}]', inline(f'[图片 1](<{image_page}>)'))

    def test_today_usage_excludes_other_days(self):
        history = History(':memory:')
        try:
            self.assertEqual(tuple(history.today_usage()), (0, None))
            history.db.executescript('''INSERT INTO usage_log (input_tokens, output_tokens, cost, created) VALUES
                (100, 20, .05, CURRENT_TIMESTAMP), (200, 30, NULL, CURRENT_TIMESTAMP),
                (900, 100, 1, datetime('now', '-1 day')),
                (900, 100, 1, datetime('now', '+1 day'));''')
            self.assertEqual(tuple(history.today_usage()), (350, .05))
        finally:
            history.close()

    def test_cache_usage_distinguishes_zero_from_unreported(self):
        self.assertIsNone(cached_input_tokens({'prompt_tokens': 1200}))
        self.assertEqual(cached_input_tokens({'prompt_tokens_details': {'cached_tokens': 0}}), 0)
        self.assertEqual(cached_input_tokens({'prompt_cache_hit_tokens': 1024}), 1024)
        history = History(':memory:')
        try:
            record = dict(task='chat', model='test', provider='test', input_tokens=1200,
                          output_tokens=30, reported=1, cost=None)
            history.usage(record)
            history.usage(dict(record, cached_input_tokens=0))
            self.assertEqual([row[0] for row in history.db.execute(
                'SELECT cached_input_tokens FROM usage_log ORDER BY id')], [None, 0])
        finally:
            history.close()

    def test_keyless_search_extracts_real_source_and_read_requires_allowed_link(self):
        html = ('<div class="result"><a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fnews">News</a>'
                '<div class="result__snippet">Actual snippet</div></div>')

        def handler(request):
            self.assertEqual(request.url.host, 'html.duckduckgo.com')
            self.assertEqual(request.content, b'q=yesterday+news')
            self.assertNotIn('authorization', request.headers)
            return httpx.Response(200, text=html)

        client = httpx.Client(transport=httpx.MockTransport(handler))
        with patch.object(web_tools.httpx, 'Client', return_value=client):
            page, = web_tools.search({'query': 'yesterday news'})
        self.assertEqual(page['url'], 'https://example.com/news')
        with patch.object(web_tools, 'fetch_page', return_value=dict(page, text='a' * 1800)) as fetch:
            with self.assertRaises(ValueError):
                web_tools.read({'url': 'http://127.0.0.1'}, {page['url']})
            fetch.assert_not_called()
            self.assertEqual(len(web_tools.read({'url': page['url']}, {page['url']})['text']), 1300)

    def test_challenge_is_not_reported_as_empty_search(self):
        client = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(202, text='<form>challenge</form>')))
        with patch.object(web_tools.httpx, 'Client', return_value=client):
            with self.assertRaisesRegex(ValueError, '限流'):
                web_tools.search({'query': 'news'})

    def test_text_docx_pdf_and_limits(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / '资料.md'
            path.write_text('# 项目\n我们正在做安卓聊天。', encoding='utf-8')
            self.assertIn('安卓', read_document(path)['content'])
            from docx import Document
            doc = Document()
            doc.add_paragraph('Word内容')
            table = doc.add_table(rows=1, cols=2)
            table.cell(0, 0).text = '表格'
            doc.save(Path(directory) / 'test.docx')
            self.assertIn('表格', read_document(Path(directory) / 'test.docx')['content'])
            from pypdf import PdfWriter
            writer = PdfWriter()
            writer.add_blank_page(width=200, height=200)
            writer.write(Path(directory) / 'empty.pdf')
            with self.assertRaisesRegex(ValueError, 'OCR'):
                read_document(Path(directory) / 'empty.pdf')

    def test_web_extraction_and_search_contract(self):
        def handler(request):
            if request.method == 'GET':
                return httpx.Response(200, headers={'content-type': 'text/html'},
                    text='<title>测试网页</title><script>secret</script><main>有效正文</main>')
            self.assertEqual(json.loads(request.content)['query'], '今天新闻')
            return httpx.Response(200, json={'results': [{'title': '新闻', 'url': 'https://example.com', 'content': '事实'}]})
        client = httpx.Client(transport=httpx.MockTransport(handler))
        with patch('talkapp.reading.httpx.Client', return_value=client), patch('talkapp.reading.public_url', side_effect=lambda value: value):
            page = fetch_page('https://example.com')
            self.assertIn('有效正文', page['text'])
            self.assertNotIn('secret', page['text'])
        client = httpx.Client(transport=httpx.MockTransport(handler))
        with patch('talkapp.reading.httpx.Client', return_value=client):
            self.assertEqual(search_web('今天新闻', key='test')[0]['title'], '新闻')

    def test_usage_reported_and_estimated_are_distinct(self):
        class Response(io.BytesIO):
            headers = {'Content-Type': 'text/event-stream'}
        data = b'data: {"choices":[{"delta":{"content":"hi"}}]}\n\ndata: {"usage":{"prompt_tokens":100,"completion_tokens":10},"choices":[]}\n\ndata: [DONE]\n'
        records = []
        with patch('urllib.request.urlopen', return_value=Response(data)):
            stream_reply(Config(api_key='test', input_price=2, output_price=4), [('user', 'hello', None)],
                         lambda _: None, threading.Event(), task='title', on_usage=records.append)
        self.assertEqual(records[0]['input_tokens'], 100)
        self.assertEqual(records[0]['reported'], 1)
        self.assertAlmostEqual(records[0]['cost'], .00024)
        with patch('urllib.request.urlopen', return_value=Response(b'data: [DONE]\n')):
            stream_reply(Config(api_key='test'), [('user', 'hello', None)], lambda _: None,
                         threading.Event(), on_usage=records.append)
        self.assertEqual(records[-1]['reported'], 0)
        self.assertIsNone(records[-1]['cost'])

    def test_attachments_follow_branch_and_delete_with_message(self):
        h = History(':memory:')
        try:
            chat = h.create()
            original = h.append(chat, 'user', 'first')
            h.attach(original, [{'name': 'note.txt', 'content': 'important'}])
            h.append(chat, 'user', 'edited', parent=None)
            self.assertEqual(h.files(original)[0]['content'], 'important')
            self.assertEqual(h.matching_message(chat, 'first')['id'], original)
            h.remove_branch(original)
            self.assertEqual(h.files(original), [])
        finally:
            h.close()

    def test_passages_contain_relevant_section(self):
        value = '普通内容' * 1000 + '目标Python方案' * 200 + '无关内容' * 1000
        self.assertIn('Python', select_passages(value, 'Python方案', 3500))
