"""Draw bounded, declarative diagrams locally. No model-generated code is run."""
import base64
import io
import json
import re
from pathlib import Path
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

from PIL import Image, ImageDraw, ImageFont

from . import vector_image


MARKER = '<<<LOCAL_DIAGRAM>>>'
REQUEST = re.compile(r'(?:画|绘制|生成|做|出|给我|来|要|想看)[^。！？\n]{0,24}(?:流程图|结构图|框图|示意图|接线图|连接图|电路图|拓扑图|插图|图表)|(?:^|[。！？！，,\s])(?:请|帮我|给我)?画(?:[一1]?[张幅个](?:[^。！？\n]+)?|图|一下|给我看)|^(?:流程图|结构图|框图|接线图|电路图|示意图|图呢)[吧。！!？?]*$')
FENCED = re.compile(r'```(?:json|svg|xml)?[ \t]*\r?\n(.*?)\r?\n```', re.IGNORECASE | re.DOTALL)
UNMARKED_START = re.compile(r'^[ \t]*(?=\{\s*"(?:components|nodes|title|links)"\s*:|<svg(?=\s|>))', re.MULTILINE)
SOURCE_REQUEST = re.compile(r'源码|源代码|代码|\b(?:json|svg|xml)\b', re.IGNORECASE)
INVALID_FORMAT = '绘图数据格式不符合要求'
INSTRUCTIONS = '''
可以在聊天内本地绘图。用户要看图、说看不到符号、或正在讲解符号/空间关系且图比文字更清楚时（包括承接前文的「好」「下一步」），直接配图，不要用字符拼图代替。一般文字问答无需画图。
先写简短说明；只在最终回复另起一行写 <<<LOCAL_DIAGRAM>>>，紧接以下一种格式，不用代码块：
- 通用插图、流程图、结构图和图表：写标准静态 SVG（如 <svg viewBox="0 0 640 400">…</svg>）。可用 g、rect、circle、ellipse、line、polyline、polygon、path、text、tspan、transform 和内联绘画样式。可用颜色名、十六进制或 RGB。请保持简单，最多 300 个元素，不用脚本、外部资源或渐变。文字留边。
- 电路原理图用标准符号 JSON，如 {"components":[{"type":"power","at":[0,0],"label":"5 V"},{"type":"switch","at":[0,0],"to":[3,0],"label":"SW1"},{"type":"resistor","at":[3,0],"to":[6,0],"label":"R1"},{"type":"led","at":[6,0],"to":[9,0],"label":"LED"},{"type":"ground","at":[9,0],"label":"GND"}]}。坐标范围 -20 到 20，x 向右、y 向上，连线端点要准确重合。可用 resistor、capacitor、polarized_capacitor、diode、led、switch、battery、wire（需 at 和 to）以及 power、ground、junction（只需 at）。只有 wire 可以斜放，其余双端元件须横放或竖放。二极管和 LED 的 at 是阳极、to 是阴极；有极性电容的 at 是正极。用 junction 标出分支连接点。不要虚构型号、引脚或面包板孔位。
每次最多输出一个绘图段；若已输出照片标注则不要再输出绘图段。'''


def circuit_svg(parts):
    import schemdraw
    from schemdraw import elements as elm

    if not isinstance(parts, list) or not 1 <= len(parts) <= 24:
        raise ValueError('Invalid circuit size')
    symbols = {
        'resistor': elm.ResistorIEC, 'capacitor': elm.Capacitor,
        'polarized_capacitor': lambda: elm.Capacitor(polar=True), 'diode': elm.Diode,
        'led': elm.LED, 'switch': elm.Switch, 'wire': elm.Line, 'battery': elm.BatteryCell,
        'power': elm.Vdd, 'ground': elm.Ground, 'junction': elm.Dot,
    }

    def point(part, key):
        value = part[key]
        if not isinstance(value, list) or len(value) != 2 or any(type(n) not in (int, float) or not -20 <= n <= 20 for n in value):
            raise ValueError('Invalid circuit coordinate')
        return tuple(value)

    drawing = schemdraw.Drawing(canvas='svg', show=False)
    for part in parts:
        kind = part['type']
        start = point(part, 'at')
        element = symbols[kind]().at(start)
        if kind not in ('power', 'ground', 'junction'):
            end = point(part, 'to')
            if start == end or (kind != 'wire' and start[0] != end[0] and start[1] != end[1]):
                raise ValueError('Circuit symbols need horizontal or vertical endpoints')
            element.to(end)
        label = _label(part.get('label'), 24).replace('$', '')
        if label:
            element.label(escape(label))
        drawing.add(element)
    svg = drawing.get_imagedata('svg').decode('utf-8')
    source = ET.fromstring(svg)
    _, _, width, height = map(float, source.attrib['viewBox'].split())
    scale = 1100 / max(width, height)
    return svg, max(1, round(width * scale)), max(1, round(height * scale))


def _label(value, size):
    return ' '.join(value.split())[:size] if isinstance(value, str) else ''


def render(payload):
    """Render a static SVG, a circuit, or a legacy block diagram as a JPEG data URL."""
    return render_result(payload)[0]


def recover_unmarked(text, user_text):
    """Render a valid bare drawing at the end of a reply that omitted its marker."""
    parsed = unmarked_drawing(text, user_text)
    if parsed:
        explanation, source = parsed
        image = render(source)
        if image:
            return explanation, image
    return text, None


def unmarked_drawing(text, user_text):
    """Find a bare drawing without rasterizing it or consuming a code example."""
    if SOURCE_REQUEST.search(user_text):
        return None
    reply = text.rstrip()
    for start in UNMARKED_START.finditer(reply, max(0, len(reply) - 18000)):
        prefix = reply[:start.start()]
        if len(re.findall(r'^\s*```', prefix, re.MULTILINE)) % 2:
            continue
        source = reply[start.end():]
        if source.startswith('<'):
            if source.endswith('</svg>'):
                return prefix.rstrip(), source
        else:
            try:
                spec = json.loads(source) if len(source) <= 6500 else None
            except (ValueError, RecursionError):
                continue
            if isinstance(spec, dict) and ('components' in spec or {'nodes', 'links'} <= spec.keys()):
                return prefix.rstrip(), source
    return None


def render_result(payload):
    """Return the image and a stage-specific message if the drawing fails."""
    payload = (payload or '').strip()
    if not payload:
        return None, '模型没有输出绘图数据'
    if len(payload) > 18000:
        return None, '绘图数据超过大小限制'
    fenced = FENCED.fullmatch(payload)
    if fenced:
        payload = fenced[1].strip()
    if payload.startswith('<'):
        return render_vector(vector_image.validated_svg, payload)
    try:
        if len(payload) <= 6500:
            spec = json.loads(payload)
            if isinstance(spec, dict) and 'components' in spec:
                return render_vector(circuit_svg, spec['components'])
            image = render_blocks(spec)
            if image:
                return image, None
    except (json.JSONDecodeError, RecursionError):
        return None, INVALID_FORMAT
    except (ValueError, OSError):
        return None, '设备未能渲染示意图'
    return None, INVALID_FORMAT


def render_vector(prepare, data):
    try:
        args = prepare(data)
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError, ET.ParseError):
        return None, INVALID_FORMAT
    except (ImportError, OSError):
        return None, '设备未能准备绘图'
    try:
        return vector_image.jpeg(*args), None
    except (ImportError, ValueError, OSError):
        return None, '设备未能渲染或编码示意图'


def render_blocks(spec):
    if not isinstance(spec, dict):
        return None
    try:
        nodes, links = spec['nodes'], spec['links']
        if not isinstance(nodes, list) or not 2 <= len(nodes) <= 8:
            return None
        if not isinstance(links, list) or not 1 <= len(links) <= 10:
            return None
        indexed = {}
        for node in nodes:
            ident, name = node['id'], _label(node['label'], 18)
            if not isinstance(ident, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,24}', ident) or ident in indexed or not name:
                return None
            indexed[ident] = (len(indexed), name)
        edges = []
        for edge in links:
            start, end = indexed[edge['from']][0], indexed[edge['to']][0]
            if start == end:
                return None
            edges.append((start, end, _label(edge.get('label'), 32)))
        title = _label(spec.get('title'), 27) or '连接示意图'
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError, ImportError, OSError, ET.ParseError):
        return None

    width = 1024
    top, row, left, right = 100, 92, 38, 550
    legend_y = top + len(indexed) * row + 22
    height = legend_y + 52 + 47 * len(edges)
    palette = ('#087d94', '#a04b0e', '#5d48a7', '#207040', '#a53669')
    font_path = str(Path(__file__).resolve().parents[1] / 'assets/fonts/roboto_regular.ttf')
    title_font, node_font, small_font = (ImageFont.truetype(font_path, size) for size in (34, 26, 23))
    with Image.new('RGB', (width, height), '#f1f6fa') as image:
        draw = ImageDraw.Draw(image)
        draw.text((left, 30), title, font=title_font, fill='#142c40')
        for index, name in indexed.values():
            y = top + index * row
            draw.rounded_rectangle((left, y, right, y + 72), radius=12, fill='white', outline='#526a7e', width=3)
            draw.text(((left + right) / 2, y + 36), name, font=node_font, anchor='mm', fill='#142c40')
        ports = [[] for _ in nodes]
        for i, (start, end, _) in enumerate(edges):
            ports[start].append(i)
            ports[end].append(i)
        for i, (start, end, label) in enumerate(edges):
            color = palette[i % len(palette)]
            lane = 584 + i * 42
            def port(index):
                return top + index * row + 8 + (ports[index].index(i) + 1) * 56 // (len(ports[index]) + 1)
            y, ty = port(start), port(end)
            draw.line(((right, y), (lane, y), (lane, ty), (right, ty)), fill=color, width=3)
            draw.polygon(((right, ty), (right + 11, ty - 4), (right + 11, ty + 4)), fill=color)
            badge_y = (y + ty) // 2
            draw.ellipse((lane - 14, badge_y - 14, lane + 14, badge_y + 14), fill=color)
            draw.text((lane, badge_y), str(i + 1), font=small_font, anchor='mm', fill='white')
            caption = label or f'{nodes[start]["label"][:16]} → {nodes[end]["label"][:16]}'
            draw.text((left, legend_y + 47 * i), f'{i + 1}. {caption}', font=small_font, fill=color)
        with io.BytesIO() as output:
            image.save(output, format='JPEG', quality=88)
            return 'data:image/jpeg;base64,' + base64.b64encode(output.getvalue()).decode('ascii')
