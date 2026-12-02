"""Rasterize local drawings with AndroidSVG on Android and resvg on desktop."""
import base64
import io
import re
import sys
from pathlib import Path
from xml.etree import ElementTree as ET

from PIL import Image, ImageColor


SVG = 'http://www.w3.org/2000/svg'
SHAPES = {
    'rect': 'x y width height rx ry', 'circle': 'cx cy r', 'ellipse': 'cx cy rx ry',
    'line': 'x1 y1 x2 y2', 'polyline': 'points', 'polygon': 'points', 'path': 'd',
    'g': '', 'text': 'x y dx dy', 'tspan': 'x y dx dy', 'title': '', 'desc': '',
}
PAINT = {'fill', 'stroke'}
STYLES = {
    'stroke-linecap': {'butt', 'round', 'square'},
    'stroke-linejoin': {'miter', 'round', 'bevel'},
    'text-anchor': {'start', 'middle', 'end'},
    'font-weight': {'normal', 'bold', '400', '500', '600', '700'},
    'font-family': {'sans-serif', 'serif', 'monospace', 'Arial', 'sans'},
}
NUMBER = r'-?(?:\d+(?:\.\d+)?|\.\d+)'
COORDS = re.compile(rf'{NUMBER}(?:[ ,]+{NUMBER})*')
PATH = re.compile(r'[MmZzLlHhVvCcSsQqTtAa0-9,. +\-\s]+')
TRANSFORM = re.compile(r'(?:(?:translate|scale|rotate|skewX|skewY|matrix)\([\d., +\-\s]+\)[\s,]*)+')
PRESENTATION = PAINT | STYLES.keys() | {'stroke-width', 'stroke-dasharray', 'opacity', 'fill-opacity', 'stroke-opacity', 'font-size'}
LENGTH = re.compile(rf'({NUMBER})(?:px)?')
ANDROID = sys.platform == 'android' or hasattr(sys, 'getandroidapilevel')
_android_svg = None


def prepare_renderer():
    """Load the APK's Java class on the startup thread before chat workers run."""
    global _android_svg
    if ANDROID:
        from jnius import JavaException, autoclass

        try:
            _android_svg = autoclass('com.caverock.androidsvg.SVG')
        except JavaException as exc:
            raise ImportError('Could not load AndroidSVG') from exc


def validated_svg(text):
    """Copy static shapes and presentation styles into fresh XML without URLs or scripts."""
    if len(text) > 18000 or '<!' in text or '<?' in text:
        raise ValueError('Invalid SVG drawing')
    source = ET.fromstring(text)
    if source.tag not in ('svg', f'{{{SVG}}}svg') or source.attrib.keys() - {'viewBox', 'width', 'height', 'version', 'style', 'role', 'aria-label'}:
        raise ValueError('Invalid SVG root')
    viewbox = re.split(r'[\s,]+', source.get('viewBox', '').strip())
    if not source.get('viewBox'):
        dimensions = [LENGTH.fullmatch(source.get(key, '')) for key in ('width', 'height')]
        if all(dimensions):
            viewbox = ['0', '0', *(match[1] for match in dimensions)]
    if len(viewbox) != 4 or any(not re.fullmatch(NUMBER, n) for n in viewbox):
        raise ValueError('Invalid SVG viewBox')
    x, y, w, h = map(float, viewbox)
    if not (abs(x) <= 10000 and abs(y) <= 10000 and 1 <= w <= 10000 and 1 <= h <= 10000):
        raise ValueError('Invalid SVG dimensions')
    scale = min(1200 / max(w, h), max(1, 320 / max(w, h)))
    width, height = max(1, round(w * scale)), max(1, round(h * scale))
    root = ET.Element('svg', xmlns=SVG, viewBox=' '.join(viewbox))
    root.attrib.update(svg_attributes(source, PRESENTATION, only_style=True))
    count = 0

    def copy_children(old, new, depth):
        nonlocal count
        if depth > 16:
            raise ValueError('Invalid SVG nesting')
        for child in old:
            count += 1
            name = child.tag.removeprefix(f'{{{SVG}}}')
            if count > 300 or name not in SHAPES:
                raise ValueError('Unsupported SVG element')
            if new.tag in ('text', 'tspan') and name != 'tspan':
                raise ValueError('Only text spans may occur within text')
            allowed = PRESENTATION | {'transform'} | set(SHAPES[name].split())
            item = ET.SubElement(new, name, svg_attributes(child, allowed))
            if name in ('text', 'tspan', 'title', 'desc'):
                item.text = (child.text or '')[:150]
                item.tail = child.tail if new.tag in ('text', 'tspan') else None
            if len(child):
                if name not in ('g', 'text', 'tspan'):
                    raise ValueError('Invalid SVG nesting')
                copy_children(child, item, depth + 1)

    copy_children(source, root, 1)
    if not count:
        raise ValueError('Empty SVG drawing')
    root.set('width', str(width))
    root.set('height', str(height))
    return ET.tostring(root, encoding='unicode'), width, height


def svg_attributes(element, allowed, *, only_style=False):
    attributes = {} if only_style else {k: v for k, v in element.items() if k not in ('style', 'id', 'role', 'aria-label')}
    for declaration in element.get('style', '').split(';'):
        if declaration.strip():
            key, separator, value = declaration.partition(':')
            if not separator or key.strip() not in PRESENTATION:
                raise ValueError('Unsupported SVG style')
            attributes[key.strip()] = value.strip()
    for key, value in attributes.items():
        if key not in allowed or not valid_attribute(key, value):
            raise ValueError('Unsupported SVG attribute')
    return attributes


def valid_attribute(key, value):
    if key in PAINT:
        if value in ('none', 'transparent'):
            return True
        try:
            ImageColor.getrgb(value)
        except ValueError:
            return False
        return True
    if key in STYLES:
        return value in STYLES[key]
    if key == 'stroke-dasharray' and value == 'none':
        return True
    pattern = {'d': PATH, 'points': COORDS, 'stroke-dasharray': COORDS, 'transform': TRANSFORM}.get(key, LENGTH)
    return (len(value) <= 8000 and bool(pattern.fullmatch(value))
            and all(abs(float(n)) <= 10000 for n in re.findall(NUMBER, value)))


def jpeg(svg, width, height):
    if ANDROID:
        from jnius import JavaException, autoclass

        if _android_svg is None:
            raise ImportError('AndroidSVG was not initialized')
        try:
            drawing = _android_svg.getFromString(svg)
            drawing.setDocumentWidth(float(width))
            drawing.setDocumentHeight(float(height))
            bitmap = autoclass('android.graphics.Bitmap').createBitmap(
                width, height, autoclass('android.graphics.Bitmap$Config').ARGB_8888)
            try:
                canvas = autoclass('android.graphics.Canvas')(bitmap)
                # drawColor is overloaded for packed int and long colors. Use
                # explicit channels so PyJNIus cannot select the long overload.
                canvas.drawARGB(255, 255, 255, 255)
                drawing.renderToCanvas(canvas)
                output = autoclass('java.io.ByteArrayOutputStream')()
                if not bitmap.compress(autoclass('android.graphics.Bitmap$CompressFormat').JPEG, 94, output):
                    raise ValueError('Could not encode SVG drawing')
                data = bytes(value & 255 for value in output.toByteArray())
            finally:
                bitmap.recycle()
        except JavaException as exc:
            raise ValueError('Could not render SVG drawing') from exc
    else:
        from resvg_py import svg_to_bytes

        font = Path(__file__).resolve().parents[1] / 'assets/fonts/roboto_regular.ttf'
        png = svg_to_bytes(svg_string=svg, width=width, height=height, dpi=96,
                           background='#ffffff', font_files=[str(font)])
        with Image.open(io.BytesIO(png)) as image, io.BytesIO() as output:
            image.convert('RGB').save(output, 'JPEG', quality=94)
            data = output.getvalue()
    return 'data:image/jpeg;base64,' + base64.b64encode(data).decode('ascii')
