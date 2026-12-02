import base64
import io
import json
import unittest

from PIL import Image

from talkapp import diagram
from talkapp.photo_annotations import MARKER as PHOTO_MARKER, split_reply, split_visual_reply


class DiagramTests(unittest.TestCase):
    def test_recovers_unmarked_circuit_after_explanation(self):
        payload = ('{"components":[{"type":"power","at":[-8,3],"label":"5 V"},'
                   '{"type":"resistor","at":[-3,3],"to":[1,3],"label":"750 Ω"},'
                   '{"type":"led","at":[4,3],"to":[7,3],"label":"LED"},'
                   '{"type":"ground","at":[9,3]},'
                   '{"type":"wire","at":[-8,3],"to":[-3,3]},'
                   '{"type":"wire","at":[1,3],"to":[4,3]},'
                   '{"type":"wire","at":[7,3],"to":[9,3]}]}')
        reply = '万用表并联测量 LED 两端电压。\n\n' + payload
        self.assertEqual(diagram.recover_unmarked(reply, '明白，下一步'),
                         ('万用表并联测量 LED 两端电压。', diagram.render(payload)))
        for text, request in ((reply, '给我看电路图的 JSON 源码'),
                              (f'示例\n```json\n{payload}\n```', '下一步'),
                              ('说明\n{"components":[]}', '下一步'),
                              ('说明\n{"status":"ok"}', '下一步')):
            self.assertEqual(diagram.recover_unmarked(text, request), (text, None))

    def test_request_and_hidden_payload(self):
        self.assertIsNotNone(diagram.REQUEST.search('画个接线示意图'))
        self.assertIsNotNone(diagram.REQUEST.search('画一张面包板接线图给我'))
        self.assertIsNone(diagram.REQUEST.search('这个电阻怎么接？'))
        self.assertIsNotNone(diagram.REQUEST.search('有了！画张笑脸鼓励一下'))
        self.assertIsNotNone(diagram.REQUEST.search('画一张吧'))
        self.assertEqual(split_reply('说明\n<<<LOCAL_', streaming=True, marker=diagram.MARKER), ('说明', ''))
        self.assertEqual(split_reply('说明\n' + diagram.MARKER + '\n{}', marker=diagram.MARKER), ('说明', '{}'))

    def test_draws_chinese_nodes_with_links(self):
        spec = {'title': '接线示意图', 'nodes': [{'id': 'a', 'label': '电源'}, {'id': 'b', 'label': '电阻'}],
                'links': [{'from': 'a', 'to': 'b', 'label': '正极接电阻'}]}
        url = diagram.render(json.dumps(spec, ensure_ascii=False))
        with Image.open(io.BytesIO(base64.b64decode(url.split(',', 1)[1]))) as image:
            self.assertEqual(image.format, 'JPEG')
            self.assertEqual(image.width, 1024)
            self.assertGreater(len(image.getcolors(1024 * 1024)), 10)
        spec['links'][0]['to'] = 'unknown'
        self.assertIsNone(diagram.render(json.dumps(spec)))
        self.assertIsNone(diagram.render('{'))
        self.assertIsNone(diagram.render('x' * 7000))

    def test_reply_can_choose_drawing_or_photo(self):
        markers = (diagram.MARKER, PHOTO_MARKER)
        self.assertEqual(split_visual_reply('说明', markers), ('说明', '', None))
        self.assertEqual(split_visual_reply('说明\n<<<LOCAL_', markers, streaming=True)[0], '说明')
        self.assertEqual(split_visual_reply(f'说明\n{PHOTO_MARKER}\n{{}}', markers), ('说明', '{}', PHOTO_MARKER))

    def test_static_illustration(self):
        svg = ('<svg viewBox="0 0 400 320"><circle cx="280" cy="80" r="28" fill="#ffbe50"/>'
               '<path d="M 45 230 Q 150 85 350 230" fill="none" stroke="#366b91" stroke-width="8"/>'
               '<text x="70" y="280" font-size="32">山和太阳</text></svg>')
        url = diagram.render(svg)
        with Image.open(io.BytesIO(base64.b64decode(url.split(',', 1)[1]))) as image:
            self.assertEqual(image.size, (400, 320))
            self.assertNotEqual(image.getpixel((280, 80)), image.getpixel((10, 10)))
        self.assertIsNone(diagram.render('<svg viewBox="0 0 400 400"><image href="https://example.com"/></svg>'))
        self.assertIsNone(diagram.render('<svg viewBox="0 0 400 400"><rect fill="url(#a)"/></svg>'))
        styled = ('<svg width="640px" height="400"><g transform="translate(20 20) rotate(15)">'
                  '<circle cx="80" cy="80" r="40" style="fill: gold; stroke: navy; stroke-width: 4px"/>'
                  '<text x="150" y="80"><tspan>笑脸</tspan></text></g></svg>')
        self.assertIsNotNone(diagram.render(styled))
        self.assertIsNone(diagram.render('<svg viewBox="0 0 400 400"><rect style="fill:url(https://example.com)"/></svg>'))

    def test_circuit_with_standard_symbols(self):
        spec = {'components': [{'type': 'power', 'at': [0, 0], 'label': '5 V'},
                               {'type': 'resistor', 'at': [0, 0], 'to': [3, 0], 'label': 'R1 & 330 Ω'},
                               {'type': 'led', 'at': [3, 0], 'to': [6, 0], 'label': 'LED'},
                               {'type': 'ground', 'at': [6, 0], 'label': 'GND'}]}
        url = diagram.render(json.dumps(spec, ensure_ascii=False))
        fenced = '```json\n' + json.dumps(spec, ensure_ascii=False) + '\n```'
        self.assertEqual(diagram.render(fenced), url)
        self.assertEqual(diagram.render_result('')[1], '模型没有输出绘图数据')
        self.assertEqual(diagram.render_result('{')[1], '绘图数据格式不符合要求')
        with Image.open(io.BytesIO(base64.b64decode(url.split(',', 1)[1]))) as image:
            self.assertEqual(image.width, 1100)
            self.assertGreater(len(image.getcolors(1200 ** 2)), 10)
        spec['components'][2]['to'] = [3, 0]
        self.assertIsNone(diagram.render(json.dumps(spec)))

    def test_switch_circuit_accepts_diagonal_wire(self):
        spec = {'components': [{'type': 'power', 'at': [0, 3], 'label': '5 V'},
                               {'type': 'wire', 'at': [0, 3], 'to': [2, 0]},
                               {'type': 'switch', 'at': [2, 0], 'to': [5, 0]},
                               {'type': 'resistor', 'at': [5, 0], 'to': [8, 0]},
                               {'type': 'led', 'at': [8, 0], 'to': [11, 0]},
                               {'type': 'ground', 'at': [11, 0]}]}
        self.assertIsNotNone(diagram.render(json.dumps(spec)))
