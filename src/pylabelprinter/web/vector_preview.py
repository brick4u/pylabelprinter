"""SVG work geometry. The print renderer remains the source of exact printer pixels."""

import io
import math
import re
import unicodedata
from bisect import bisect_left
from contextlib import ExitStack
from xml.etree import ElementTree as ET

from PIL import Image, ImageChops, ImageDraw, ImageFont

from ..template import LabelTemplate, TemplateRenderer, _substitute_in_obj, mm_to_px, parse_dimension


def _n(value):
    return f"{value:.7f}".rstrip("0").rstrip(".") if abs(value) >= 0.00000005 else "0"


def _numbers(*values):
    return " ".join(map(_n, values))


def _node(parent, tag, **attrs):
    return ET.SubElement(parent, tag, {key: val if isinstance(val, str) else _n(val)
                                      for key, val in attrs.items()})


def _extents(points):
    x, y = zip(*points)
    return min(x), min(y), max(x), max(y)


def _bounds(rect, mm):
    if rect is None:
        return None
    x, y, right, bottom = rect
    return [v * mm for v in (x, y, right - x, bottom - y)]


def _rectangle_path(x, y, width, height):
    return f"M{_numbers(x, y)}h{_n(width)}v{_n(height)}h{_n(-width)}z"


def _ink_path(parent, commands, *, crisp=False):
    if commands:
        attrs = {"shape-rendering": "crispEdges"} if crisp else {}
        ET.SubElement(parent, "path", {"d": commands, "fill": "black", **attrs})


def _matrix(parent, transform, mm):
    # The children use printer dots as local units. The outer, drag-target group
    # deliberately remains untransformed and lives directly in label millimeters.
    return _node(parent, "g", transform=f"matrix({_numbers(*(v * mm for v in transform))})")


def _barcode_artwork(parent, transform, mm, width, height, ink):
    # Emit axis-aligned label-space vectors: Firefox's on-screen compositor
    # can resample transformed paths even with crispEdges. Bake translation
    # and quarter turns into the exact dot coordinates, not screen pixels.
    a, b, c, d, x, y = transform

    def box(left, top, right, bottom):
        x1, x2 = a * left + c * top + x, a * right + c * bottom + x
        y1, y2 = b * left + d * top + y, b * right + d * bottom + y
        return min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)

    # The backing also needs crisp edges when it covers earlier artwork.
    shape = _node(parent, "g", **{"shape-rendering": "crispEdges"})
    l, t, r, btm = box(0, 0, width, height)
    _node(shape, "rect", x=l * mm, y=t * mm, width=(r - l) * mm, height=(btm - t) * mm,
          fill="white")
    commands = []
    for run in ink:
        l, t, r, btm = (edge * mm for edge in box(*run))
        commands.append(f"M{_numbers(l, t)}H{_n(r)}V{_n(btm)}H{_n(l)}z")
    _ink_path(shape, "".join(commands))


def _rotation(width, height, angle):
    """Pillow's expanded rotation box and the forward, screen-coordinate rotation."""
    cos = round(math.cos(math.radians(angle)), 15)
    sin = round(math.sin(math.radians(angle)), 15)
    if angle % 90 == 0:
        w, h = (height, width) if angle % 180 else (width, height)
    else:
        # Match Image.rotate(expand=True)'s integer box around the original center.
        cx, cy = width / 2, height / 2
        ex = abs(cos) * cx + abs(sin) * cy
        ey = abs(sin) * cx + abs(cos) * cy
        w = math.ceil(cx + ex) - math.floor(cx - ex)
        h = math.ceil(cy + ey) - math.floor(cy - ey)
    return w, h, (cos, -sin, sin, cos, (w - cos * width - sin * height) / 2,
                  (h + sin * width - cos * height) / 2)


def _placed(transform, x, y):
    a, b, c, d, e, f = transform
    return a, b, c, d, e + x, f + y


def _line(group, element, mm, dpi):
    def point(name):
        p = element[name]
        return tuple(mm_to_px(parse_dimension(p[axis]), dpi) for axis in ("x", "y"))

    x1, y1 = point("start")
    x2, y2 = point("end")
    width = max(1, mm_to_px(parse_dimension(element.get("width", "1px")), dpi))
    length = math.hypot(x2 - x1, y2 - y1)
    if length == 0:
        _ink_path(_matrix(group, (1, 0, 0, 1, 0, 0), mm), _rectangle_path(x1, y1, 1, 1))
        return x1, y1, x1 + 1, y1 + 1
    ux, uy = (x2 - x1) / length, (y2 - y1) / length
    # Anchor endpoints at the centers of the printer dots. For even widths,
    # bias the cross-axis by half a dot, as in Pillow's line drawing.
    low = -width / 2 + (0 if width % 2 else .5)
    high = low + width
    nx, ny = (-uy, ux) if abs(ux) >= abs(uy) else (uy, -ux)
    corners = [
        (x + .5 + along * ux + across * nx, y + .5 + along * uy + across * ny)
        for x, y, along, across in ((x1, y1, -.5, low), (x2, y2, .5, low),
                                    (x2, y2, .5, high), (x1, y1, -.5, high))
    ]
    _ink_path(_matrix(group, (1, 0, 0, 1, 0, 0), mm),
              "M" + "L".join(_numbers(*p) for p in corners) + "z")
    return _extents(corners)


def _box_size(element, dpi):
    width = parse_dimension(element.get("width", "10mm"))
    height = parse_dimension(element.get("height", width))
    return mm_to_px(width, dpi), mm_to_px(height, dpi)


def _qr(group, element, template, renderer, mm):
    import qrcode

    width, height = _box_size(element, renderer.dpi)
    if width < 1 or height < 1:
        raise ValueError("QR dimensions must be at least one pixel")
    qr = qrcode.QRCode(version=1, error_correction=qrcode.constants.ERROR_CORRECT_M, border=0)
    qr.add_data(str(element.get("data", "")))
    qr.make(fit=True)
    matrix = qr.get_matrix()
    count = len(matrix)
    # Nearest sampled module edges, matching Pillow's native printer-dot resize.
    def edges(size):
        # Include the 10 source samples per module used by the print renderer.
        ramp = Image.new("L", (count * 10, 1))
        ramp.putdata([i for i in range(count) for _ in range(10)])
        samples = ramp.resize((size, 1), Image.Resampling.NEAREST).tobytes()
        return [bisect_left(samples, i) for i in range(count + 1)]

    cols, rows = edges(width), edges(height)
    x, y = renderer._get_position(element, template, width, height)
    runs = []
    for i, row in enumerate(matrix):
        h = rows[i + 1] - rows[i]
        if h:
            for run in re.finditer(r"1+", "".join("1" if bit else "0" for bit in row)):
                left, right = cols[run.start()], cols[run.end()]
                if right > left:
                    runs.append((left, rows[i], right, rows[i + 1]))
    _barcode_artwork(group, (1, 0, 0, 1, x, y), mm, width, height, runs)
    return x, y, x + width, y + height


def _code128(group, element, template, renderer, mm):
    from barcode import Code128
    from barcode.errors import BarcodeError

    data = element.get("data")
    if data is None or data == "":
        raise ValueError("Code128 element requires non-empty 'data'")
    if "width" not in element:
        raise ValueError("Code128 element requires 'width' including quiet zones")
    width = mm_to_px(parse_dimension(element["width"]), renderer.dpi)
    height = mm_to_px(parse_dimension(element.get("height", "10mm")), renderer.dpi)
    if height < 1:
        raise ValueError("Code128 height must be at least one pixel")
    try:
        (pattern,) = Code128(str(data)).build()
    except BarcodeError as exc:
        raise ValueError(f"Invalid Code128 data: {exc}") from exc
    min_width = len(pattern) + 20  # Two ten-module quiet zones.
    module = width // min_width
    if module < 1:
        raise ValueError(f"Code128 width is too narrow: {width} pixels at {renderer.dpi} DPI; "
                         f"need at least {min_width} pixels including quiet zones")
    src_angle = str(element.get("rotate", 0))
    if src_angle not in ("0", "90", "180", "270"):
        raise ValueError("Code128 rotate must be 0, 90, 180 or 270 degrees")
    w, h, rotation = _rotation(width, height, int(src_angle))
    x, y = renderer._get_position(element, template, w, h)
    # Unlike exact print, editable work geometry can straddle the label or overlap
    # other geometry: the editor must be able to move it back into a valid position.
    left = (width - len(pattern) * module) // 2
    ink = ((left + run.start() * module, 0, left + run.end() * module, height)
           for run in re.finditer(r"1+", pattern))
    _barcode_artwork(group, _placed(rotation, x, y), mm, width, height, ink)
    return x, y, x + w, y + h


def _font_outline(font, cache, stack):
    try:
        from fontTools.ttLib import TTFont
    except ImportError:
        return None
    path = font.path
    # Font IDs loaded by Pillow from a file object keep the exact face as bytes.
    if not isinstance(path, (bytes, str)):
        path = font.font_bytes
    if path not in cache:
        try:
            if isinstance(path, bytes):
                file = io.BytesIO(path)
            else:
                file = path
            tt = stack.enter_context(TTFont(file))
            cache[path] = tt.getGlyphSet(), tt.getBestCmap(), tt["head"].unitsPerEm
        except (OSError, ValueError, KeyError):
            cache[path] = None
    return cache[path]


def _outline_text(text, font, outline, align, anchor, origin, rotation, measure):
    """Draw simple LTR text as glyph outlines, using Pillow advances and line metrics.

    Contextual or bidirectional runs fall back to the same shaping Pillow uses to
    print. Do not silently substitute unshaped Unicode glyphs in the work view.
    """
    glyphs, cmap, em = outline
    from fontTools.pens.boundsPen import BoundsPen
    from fontTools.pens.svgPathPen import SVGPathPen
    from fontTools.pens.transformPen import TransformPen
    from fontTools.misc.transform import Transform

    lines = text.split("\n")
    widths = [font.getlength(line) for line in lines]
    line_height = measure.textbbox((0, 0), "A", font=font)[3] + 4
    x, y = origin
    if anchor != "ls":
        y += font.getmetrics()[0]
    scale = font.size / em
    path_pen = SVGPathPen(glyphs, ntos=_n)
    bounds_pen = BoundsPen(glyphs)
    for line, width in zip(lines, widths):
        if any(ord(ch) not in cmap or unicodedata.bidirectional(ch) not in
               {"L", "EN", "ES", "ET", "CS", "ON", "WS"} or
               (ord(ch) > 0x052f and not 0x2000 <= ord(ch) <= 0x206f) for ch in line):
            return None
        if font.layout_engine == ImageFont.Layout.RAQM and font.getlength(
            line, features=["-liga", "-clig", "-calt", "-rlig"]
        ) != width:
            return None
        dx = (max(widths) - width) * {"center": .5, "right": 1}.get(align, 0)
        advance = 0
        previous = ""
        previous_length = 0
        for ch in line:
            length = font.getlength(ch)
            if previous:
                advance += font.getlength(previous + ch) - previous_length - length
            glyph = glyphs[cmap[ord(ch)]]
            transform = Transform(scale, 0, 0, -scale, x + dx + advance, y)
            glyph.draw(TransformPen(path_pen, transform))
            glyph.draw(TransformPen(bounds_pen, Transform(*rotation).transform(transform)))
            advance += length
            previous, previous_length = ch, length
        if abs(advance - width) > .25:
            return None
        y += line_height
    return path_pen.getCommands(), bounds_pen.bounds


def _mask_geometry(mask, *, cutoff=192):
    # Combine identical runs on successive scan lines to keep the fallback compact.
    binary = mask.point([255 if v < cutoff else 0 for v in range(256)])
    bounds = binary.getbbox()
    if bounds is None:
        return "", None
    left, top, right, bottom = bounds
    data = binary.crop(bounds).tobytes()
    stride = right - left
    active = {}
    path = []
    for y in range(top, bottom + 1):
        row_start = (y - top) * stride
        row = data[row_start:row_start + stride]
        runs = {(left + run.start(), len(run[0])) for run in re.finditer(rb"\xff+", row)}
        for run in active.keys() - runs:
            start = active.pop(run)
            path.append(_rectangle_path(run[0], start, run[1], y - start))
        for run in runs:
            active.setdefault(run, y)
    return "".join(path), bounds


def _text(group, element, template, renderer, mm, cache, stack):
    text = str(element.get("text", ""))
    if not text.strip():
        return None
    font = renderer._get_font(parse_dimension(element.get("size", "3mm")),
                              bool(element.get("bold", False)), element.get("font"))
    align = str(element.get("align", "left")).lower()
    angle = int(element.get("rotate", 0)) % 360
    measure = ImageDraw.Draw(Image.new("L", (1, 1)))
    multiline = "\n" in text
    bbox_fn = measure.multiline_textbbox if multiline else measure.textbbox
    anchor = "ls" if not angle and element.get("baseline", False) else None
    align_args = {"align": align} if multiline else {}
    text_args = {"font": font, "anchor": anchor, **align_args}
    bbox = bbox_fn((0, 0), text, **text_args)
    width, height = bbox[2] - bbox[0], bbox[3] - bbox[1]
    if angle:
        width, height = max(1, round(width)), max(1, round(height))
    layout = max(width, mm_to_px(parse_dimension(element.get("width", 0)), renderer.dpi))
    alignment = {"center": (layout - width) // 2, "right": layout - width}.get(align, 0)
    if angle:
        w, h, rotation = _rotation(layout, height, angle)
        x, y = renderer._get_position(element, template, w, h)
        origin = alignment - bbox[0], -bbox[1]
        rotation = _placed(rotation, x, y)
    else:
        x, y = renderer._get_position(element, template, layout, height)
        x += alignment
        if anchor == "ls":
            if "top" in element:
                y = mm_to_px(parse_dimension(element["top"]), renderer.dpi)
            elif "bottom" in element:
                y = (mm_to_px(template.height_mm, renderer.dpi)
                     - mm_to_px(parse_dimension(element["bottom"]), renderer.dpi) - bbox[3])
        else:
            x -= bbox[0]
            y -= bbox[1]
        # Keep all text coordinates local to its measured ink box.
        left, top = math.floor(x + bbox[0]), math.floor(y + bbox[1])
        origin = x - left, y - top
        rotation = (1, 0, 0, 1, left, top)

    outline = _font_outline(font, cache, stack)
    drawn = (_outline_text(text, font, outline, align, anchor, origin, rotation, measure)
             if outline and outline[1] else None)
    if drawn is not None:
        commands, rect = drawn
        if commands:
            _ink_path(_matrix(group, rotation, mm), commands)
        return rect

    # Optional-fontTools / complex script fallback: trace the native font mask.
    # Rotate before tracing so the preview also preserves native bitmap placement.
    if angle:
        mask, _, _ = renderer._build_text_image(text, font, align, multiline, element)
        mask = mask.rotate(angle, expand=True, fillcolor=255)
        left, top = renderer._get_position(element, template, *mask.size)
    else:
        mask = Image.new("L", (max(1, math.ceil(width) + 2), max(1, math.ceil(height) + 2)), 255)
        draw = ImageDraw.Draw(mask)
        (draw.multiline_text if multiline else draw.text)(origin, text, fill=0, **text_args)
    commands, rect = _mask_geometry(mask)
    if rect is None:
        return None
    _ink_path(_matrix(group, (1, 0, 0, 1, left, top), mm), commands, crisp=True)
    return rect[0] + left, rect[1] + top, rect[2] + left, rect[3] + top


_SVG_UNIT = {"": 1, "px": 1, "in": 96, "cm": 96 / 2.54, "mm": 96 / 25.4,
             "pt": 96 / 72, "pc": 16, "em": 16, "ex": 8}


def _svg_uv(value):
    match = re.fullmatch(r"\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*([a-z]*)\s*", value)
    return float(match[1]) * _SVG_UNIT.get(match[2], 0) if match else 0


def _source_svg(group, element, template, renderer, mm):
    # Use the service's authoritative strict allowlist again at the SVG boundary.
    # In particular, never accept paths here or feed untrusted SVG to a renderer.
    from .label_web import SVG_META, SVG_NS, inspect_svg

    if "src" in element or not isinstance(element.get("data"), str):
        raise ValueError("Vector SVG requires sanitized inline geometry")
    root = ET.fromstring(inspect_svg(element["data"].encode("utf-8")))
    for node in root.iter():
        if node.tag.startswith(SVG_NS):
            node.tag = node.tag[len(SVG_NS):]
        node.text = node.tail = None
        for attr in SVG_META - {"preserveAspectRatio"}:
            node.attrib.pop(attr, None)
        node.attrib.pop("enable-background", None)
        # Flatten the already-validated presentation properties. No CSS string,
        # resource references, IDs or user strings are returned to the browser.
        for prop in node.attrib.pop("style", "").split(";"):
            if prop.strip():
                key, value = prop.split(":", 1)
                node.set(key.strip(), value.strip())
    for node in root.iter():
        for child in list(node):
            if child.tag in {"title", "desc", "defs"}:
                node.remove(child)

    box = root.get("viewBox")
    if box is None:
        w, h = (_svg_uv(root.get(axis, "")) for axis in ("width", "height"))
        box = _numbers(0, 0, w, h)
    coords = re.split(r"[,\s]+", box.strip())
    if len(coords) != 4 or any(float(coord) <= 0 for coord in coords[2:]):
        raise ValueError("SVG viewport needs a positive width and height")

    width, height = _box_size(element, renderer.dpi)
    if width < 1 or height < 1:
        raise ValueError("SVG dimensions must be at least one pixel")
    x, y = renderer._get_position(element, template, width, height)
    viewport = ET.Element("svg", {"viewBox": box, "overflow": "hidden"})
    aspect = root.attrib.pop("preserveAspectRatio", None)
    if aspect is not None:
        viewport.set("preserveAspectRatio", aspect)
    for key in ("x", "y", "width", "height", "viewBox"):
        root.attrib.pop(key, None)
    # Apply source-root transforms and paint in its own user coordinates, inside
    # the viewport managed by native placement.
    root.tag = "g"
    viewport.append(root)
    bounds = _svg_bounds(viewport, width, height, x, y)
    viewport.attrib.update({"x": _n(x * mm), "y": _n(y * mm), "width": _n(width * mm),
                            "height": _n(height * mm)})
    group.append(viewport)
    return bounds


def _svg_bounds(viewport, width, height, x, y):
    """Measure imported ink; the returned artwork is still the source vectors."""
    from cairosvg.surface import PNGSurface

    def no_resource(url, resource_type):
        raise ValueError("External SVG resources are not supported")

    # A bounded, offline alpha/luminance probe handles clipping, transformed
    # paths, paint, and transparency without sending a bitmap to the editor.
    scale = min(1, 256 / max(width, height))
    w, h = max(1, round(width * scale)), max(1, round(height * scale))
    raw = PNGSurface.convert(bytestring=ET.tostring(viewport), output_width=w, output_height=h,
                             url_fetcher=no_resource)
    with Image.open(io.BytesIO(raw)) as image:
        rgba = image.convert("RGBA")
    ink = ImageChops.multiply(ImageChops.invert(rgba.convert("L")), rgba.getchannel("A"))
    rect = ink.getbbox()
    if rect is None:
        return None
    l, t, r, b = rect
    return x + l * width / w, y + t * height / h, x + r * width / w, y + b * height / h


def render_vector_preview(data, *, dpi=203, variables=None, font_map=None):
    """Return one millimeter-space scene as ordered, inert SVG group fragments.

    `data` is validated native template data with SVG assets already inlined.
    Each element has an SVG `g` with no own transform and `[x, y, width, height]`
    bounds in label millimeters (or `None` when empty). Translating that group
    moves the original geometry by the same label-space delta.
    """
    template = data if isinstance(data, LabelTemplate) else LabelTemplate.from_data(data)
    renderer = TemplateRenderer(dpi=dpi, font_map=font_map)
    mm = 25.4 / dpi
    elements = []
    handlers = {"qrcode": _qr, "code128": _code128, "svg": _source_svg}
    with ExitStack() as stack:
        fonts = {}
        for raw in template.elements:
            group = ET.Element("g")
            kind = raw.get("type", "").lower()
            element = raw if kind == "svg" or not variables else _substitute_in_obj(raw, variables)
            if kind == "text":
                rect = _text(group, element, template, renderer, mm, fonts, stack)
            elif kind == "line":
                rect = _line(group, element, mm, dpi)
            elif kind in handlers:
                rect = handlers[kind](group, element, template, renderer, mm)
            else:
                raise ValueError(f"Unknown element type: {kind}")
            elements.append({"svg": ET.tostring(group, encoding="unicode"), "bounds": _bounds(rect, mm)})
    return {"width": template.width_mm, "height": template.height_mm, "elements": elements}
