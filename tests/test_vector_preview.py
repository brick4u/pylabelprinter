"""Offline geometry checks with synthetic labels and payloads."""

import io
from xml.etree import ElementTree as ET

import pytest
from PIL import Image, ImageChops

from pylabelprinter.template import LabelTemplate, TemplateRenderer, mm_to_px, render_template
from pylabelprinter.web import vector_preview


def _scene(elements, *, dpi=203, variables=None, font_map=None, width=50, height=40):
    data = {"label": {"width": width, "height": height}, "elements": elements}
    return data, vector_preview.render_vector_preview(data, dpi=dpi, variables=variables,
                                                      font_map=font_map)


def _render_scene(scene, dpi):
    """Align one SVG device unit per printer dot for geometry parity checks."""
    cairosvg = pytest.importorskip("cairosvg")
    w, h = (mm_to_px(scene[axis], dpi) for axis in ("width", "height"))
    vw, vh = (n * 25.4 / dpi for n in (w, h))
    groups = "".join(e["svg"] for e in scene["elements"])
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {vw} {vh}">'
           f'{groups}</svg>')
    raw = cairosvg.svg2png(bytestring=svg.encode(), output_width=w, output_height=h,
                          background_color="white")
    return Image.open(io.BytesIO(raw)).convert("L")


def _ink_bbox(image, cutoff=128):
    return image.point(lambda value: 255 if value < cutoff else 0).getbbox()


def test_scene_uses_native_order_and_moveable_groups():
    _, scene = _scene([
        {"type": "text", "text": " "},
        {"type": "line", "start": {"x": 1, "y": 2}, "end": {"x": 7, "y": 2}},
        {"type": "text", "text": "{sample}", "top": 10},
    ], variables={"sample": "ABC"})
    assert (scene["width"], scene["height"]) == (50, 40)
    assert len(scene["elements"]) == 3
    assert scene["elements"][0]["bounds"] is None
    assert scene["elements"][1]["bounds"] == pytest.approx([.87586, 1.87685, 6.13103, .12512],
                                                            abs=.0001)
    assert scene["elements"][2]["bounds"][2] > 4
    for e in scene["elements"]:
        group = ET.fromstring(e["svg"])
        assert group.tag == "g" and not group.attrib
        assert all(node.tag in {"g", "path"} for node in group.iter())


@pytest.mark.parametrize("dpi", [203, 300])
@pytest.mark.parametrize("angle", [0, 90, 180, 270])
def test_code128_crisp_geometry_matches_native_dots(dpi, angle):
    pytest.importorskip("barcode")
    data, scene = _scene([
        {"type": "code128", "data": "{sample}", "width": 27.1, "height": 5.2,
         "rotate": angle, "right": 3.2, "bottom": 2.6},
    ], dpi=dpi, variables={"sample": "012345"})
    exact = render_template(LabelTemplate.from_data(data), dpi=dpi, variables={"sample": "012345"})
    work = _render_scene(scene, dpi)
    assert ImageChops.difference(work, exact).getbbox() is None
    element = scene["elements"][0]
    w, h = [mm_to_px(v, dpi) for v in (27.1, 5.2)]
    if angle % 180:
        w, h = h, w
    assert element["bounds"][2:] == pytest.approx([w * 25.4 / dpi, h * 25.4 / dpi])
    shape = ET.fromstring(element["svg"]).find("g")
    assert shape.get("shape-rendering") == "crispEdges"
    assert [(node.tag, node.get("fill")) for node in shape] == [("rect", "white"), ("path", "black")]


def test_qr_nonsquare_modules_match_native_dots():
    pytest.importorskip("qrcode")
    data, scene = _scene([{"type": "qrcode", "data": "ABC-123", "width": 9.5, "height": 12.2,
                           "left": 2, "bottom": 3}], dpi=300)
    exact = render_template(LabelTemplate.from_data(data), dpi=300)
    assert ImageChops.difference(_render_scene(scene, 300), exact).getbbox() is None


@pytest.mark.parametrize("barcode", [
    {"type": "code128", "data": "012345", "width": 28.1, "height": 4.8, "rotate": angle}
    for angle in (0, 90, 180, 270)
] + [{"type": "qrcode", "data": "ABC-123", "width": 19.5, "height": 16.2}])
def test_barcode_backing_has_no_fringe_at_fractional_scale(barcode):
    cairosvg = pytest.importorskip("cairosvg")
    _, scene = _scene([{**barcode, "left": 2.3, "top": 2.7}], width=47.6, height=40.5)
    artwork = scene["elements"][0]["svg"]
    assert all("transform" not in node.attrib for node in ET.fromstring(artwork).iter())
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 47.6 40.5">{artwork}</svg>'
    # Model the barcode overlapping earlier dark artwork in the work view.
    raw = cairosvg.svg2png(bytestring=svg.encode(), output_width=257, output_height=219,
                           background_color="black")
    with Image.open(io.BytesIO(raw)) as image:
        assert set(image.convert("L").tobytes()) == {0, 255}


@pytest.mark.parametrize("start,end", [({"x": 2, "y": 4}, {"x": 8, "y": 4}),
                                       ({"x": 8, "y": 4}, {"x": 2, "y": 4}),
                                       ({"x": 3, "y": 4}, {"x": 3, "y": 2})])
def test_orthogonal_line_stroke_matches_native(start, end):
    dpi = 203
    data, scene = _scene([{"type": "line", "start": start, "end": end, "width": .3}], dpi=dpi)
    exact = render_template(LabelTemplate.from_data(data), dpi=dpi)
    assert ImageChops.difference(_render_scene(scene, dpi), exact).getbbox() is None


@pytest.mark.parametrize("angle", [0, 90, 32])
def test_text_fallback_preserves_native_baseline_layout_and_rotation(monkeypatch, angle):
    monkeypatch.setattr(vector_preview, "_font_outline", lambda *args: None)
    font_map = {"test-face": TemplateRenderer()._get_bundled_font_path()}
    data, scene = _scene([{"type": "text", "text": "gA\nAV", "font": "test-face", "size": 4,
                           "baseline": True, "align": "center", "width": 14,
                           "right": 6, "bottom": 5, "rotate": angle}], font_map=font_map)
    exact = render_template(LabelTemplate.from_data(data), font_map=font_map)
    work = _render_scene(scene, 203)
    # The fallback traces native coverage below its documented cutoff as SVG runs.
    expected = exact.point(lambda v: 0 if v < 192 else 255)
    assert ImageChops.difference(work, expected).getbbox() is None
    x, y, w, h = scene["elements"][0]["bounds"]
    assert [v * 203 / 25.4 for v in (x, y, x + w, y + h)] == pytest.approx(_ink_bbox(work))


def test_outlines_use_selected_font_and_native_baseline():
    pytest.importorskip("fontTools")
    font_map = {"face-a": TemplateRenderer()._get_bundled_font_path(),
                "face-b": TemplateRenderer()._get_bundled_font_path().replace(".ttf", "-Bold.ttf")}
    elements = [{"type": "text", "text": "AV Ag", "size": 6, "font": name,
                 "baseline": True, "top": 12, "left": 8} for name in font_map]
    data, first = _scene(elements[:1], font_map=font_map)
    _, second = _scene(elements[1:], font_map=font_map)
    a, b = [ET.fromstring(scene["elements"][0]["svg"]).find(".//path") for scene in (first, second)]
    assert a.get("d") != b.get("d")
    assert "Q" in a.get("d") and a.get("shape-rendering") is None
    expected = _ink_bbox(render_template(LabelTemplate.from_data(data), font_map=font_map))
    assert _ink_bbox(_render_scene(first, 203)) == pytest.approx(expected, abs=1)


def test_safe_svg_stays_geometry_and_keeps_source_viewport():
    pytest.importorskip("cairosvg")
    _, scene = _scene([{"type": "svg", "left": 2, "bottom": 4, "width": 10, "height": 5,
                        "data": '<svg xmlns="http://www.w3.org/2000/svg" width="20" height="10" '
                                'preserveAspectRatio="none"><title>Ignore</title><g id="test">'
                                '<path style="fill:black;stroke:none" d="M0 0H20V10H0Z" />'
                                '</g></svg>'}])
    element = scene["elements"][0]
    svg = ET.fromstring(element["svg"]).find("svg")
    assert svg.get("viewBox") == "0 0 20 10"
    assert svg.get("preserveAspectRatio") == "none"
    assert svg.find("title") is None and svg.find("g").get("id") is None
    assert svg.find(".//path").get("fill") == "black"
    assert svg.find(".//path").get("style") is None
    x, y, w, h = element["bounds"]
    assert [v * 203 / 25.4 for v in (x, y, x + w, y + h)] == pytest.approx(
        _ink_bbox(_render_scene(scene, 203)))


def test_imported_svg_bounds_follow_transformed_ink_not_viewport():
    pytest.importorskip("cairosvg")
    _, scene = _scene([{"type": "svg", "width": 12, "height": 12, "left": 5, "top": 4,
                        "data": '<svg viewBox="0 0 12 12" transform="translate(1 0)">'
                                '<circle cx="5" cy="6" r="3"/><rect width="12" height="12" '
                                'fill="none" /></svg>'}])
    x, y, w, h = scene["elements"][0]["bounds"]
    preview_bounds = _ink_bbox(_render_scene(scene, 203))
    assert w == pytest.approx(6, abs=.2) and h == pytest.approx(6, abs=.2)
    assert [v * 203 / 25.4 for v in (x, y, x + w, y + h)] == pytest.approx(preview_bounds, abs=1.01)


@pytest.mark.parametrize("source", [
    {"src": "local.svg"},
    {"data": '<svg><script>alert(1)</script></svg>'},
    {"data": '<svg><rect onclick="alert(1)" /></svg>'},
    {"data": '<svg><rect fill="url(https://example.invalid/a)" /></svg>'},
    {"data": '<svg><image href="https://example.invalid/a" /></svg>'},
    {"data": '<!DOCTYPE svg [<!ENTITY x "abc">]><svg>&x;</svg>'},
    {"data": '<svg><title>{sample}</title></svg>'},
    {"data": '<svg xmlns:other="urn:other"><other:rect /></svg>'},
])
def test_never_passes_active_or_external_source_markup_through(source):
    with pytest.raises(ValueError):
        _scene([{"type": "svg", **source}], variables={"sample": "ABC"})
