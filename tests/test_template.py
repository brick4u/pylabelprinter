import shutil
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

from pylabelprinter import template as template_module
from pylabelprinter.template import LabelTemplate, mm_to_px, print_template, render_template


def _black_pixel_rows(image):
    width, height = image.size
    pixels = image.load()
    rows = []

    for y in range(height):
        for x in range(width):
            if pixels[x, y] < 255:
                rows.append(y)
                break

    return rows


def test_text_baseline_moves_text_up_for_same_y():
    yaml_top = """
label:
  width: 30mm
  height: 20mm

elements:
  - type: text
    left: 2mm
    top: 18mm
    size: 3mm
    text: "gyp"
"""

    yaml_baseline = """
label:
  width: 30mm
  height: 20mm

elements:
  - type: text
    left: 2mm
    top: 18mm
    baseline: true
    size: 3mm
    text: "gyp"
"""

    image_top = render_template(yaml_top)
    image_baseline = render_template(yaml_baseline)

    rows_top = _black_pixel_rows(image_top)
    rows_baseline = _black_pixel_rows(image_baseline)

    assert rows_top
    assert rows_baseline
    assert max(rows_baseline) < max(rows_top)


def test_text_baseline_keeps_bottom_margin_inside_label():
    yaml_baseline = """
label:
  width: 30mm
  height: 20mm

elements:
  - type: text
    left: 2mm
    top: 18mm
    baseline: true
    size: 3mm
    text: "gyp"
"""

    image_baseline = render_template(yaml_baseline)
    rows_baseline = _black_pixel_rows(image_baseline)

    assert rows_baseline
    assert max(rows_baseline) < image_baseline.height - 1


def test_line_element_draws_vertical_line():
    yaml_line = """
label:
  width: 30mm
  height: 20mm

elements:
  - type: line
    start:
      x: 10mm
      y: 0mm
    end:
      x: 10mm
      y: 20mm
    width: 1mm
"""

    image = render_template(yaml_line)
    pixels = image.load()
    x = mm_to_px(10)

    black_pixels = 0
    for y in range(image.height):
        if pixels[x, y] < 255:
            black_pixels += 1

    assert black_pixels > image.height // 2


def test_multiline_text_renders_without_error():
    yaml_text = """
label:
  width: 40mm
  height: 30mm

elements:
  - type: text
    left: 2mm
    top: 17mm
    size: 6mm
    text: |
      EXAMPLE1
      000001
"""

    image = render_template(yaml_text)

    assert _black_pixel_rows(image)


def _black_pixel_cols(image):
    width, height = image.size
    pixels = image.load()
    cols = []
    for x in range(width):
        for y in range(height):
            if pixels[x, y] < 255:
                cols.append(x)
                break
    return cols


def _black_pixel_count(image):
    width, height = image.size
    pixels = image.load()
    return sum(
        1
        for y in range(height)
        for x in range(width)
        if pixels[x, y] < 255
    )


def test_bold_renders_more_ink_than_regular():
    yaml_regular = """
label:
  width: 40mm
  height: 20mm

elements:
  - type: text
    left: 2mm
    top: 8mm
    size: 4mm
    text: "Muster"
"""
    yaml_bold = yaml_regular.replace('text: "Muster"', 'bold: true\n    text: "Muster"')

    regular = render_template(yaml_regular)
    bold = render_template(yaml_bold)

    assert _black_pixel_count(bold) > _black_pixel_count(regular)


def test_rotate_90_swaps_text_extent():
    yaml_h = """
label:
  width: 40mm
  height: 40mm

elements:
  - type: text
    left: 2mm
    top: 18mm
    size: 3mm
    text: "ABCDEFGHIJ"
"""
    yaml_v = yaml_h.replace('text: "ABCDEFGHIJ"', 'rotate: 90\n    text: "ABCDEFGHIJ"')

    horizontal = render_template(yaml_h)
    vertical = render_template(yaml_v)

    h_cols = _black_pixel_cols(horizontal)
    h_rows = _black_pixel_rows(horizontal)
    v_cols = _black_pixel_cols(vertical)
    v_rows = _black_pixel_rows(vertical)

    # Horizontal: breit & flach; nach 90°-Drehung: schmal & hoch
    assert (max(h_cols) - min(h_cols)) > (max(h_rows) - min(h_rows))
    assert (max(v_rows) - min(v_rows)) > (max(v_cols) - min(v_cols))


def test_align_center_offsets_short_line():
    yaml_left = """
label:
  width: 60mm
  height: 30mm

elements:
  - type: text
    left: 2mm
    top: 10mm
    size: 4mm
    text: "X\\nWWWWWWWW"
"""
    yaml_center = yaml_left.replace(
        'size: 4mm', 'size: 4mm\n    align: center'
    )

    left = render_template(yaml_left)
    center = render_template(yaml_center)

    # Bei left-align beginnt das schmale "X" am linken Rand der Box;
    # bei center-align ist die erste schwarze Spalte weiter rechts.
    assert min(_black_pixel_cols(center)) > min(_black_pixel_cols(left))


def test_align_center_uses_explicit_width_box():
    yaml_left = """
label:
  width: 60mm
  height: 20mm

elements:
  - type: text
    left: 2mm
    top: 8mm
    width: 20mm
    size: 4mm
    text: "X"
"""
    yaml_center = yaml_left.replace(
        'size: 4mm', 'size: 4mm\n    align: center'
    )

    left = render_template(yaml_left)
    center = render_template(yaml_center)

    assert min(_black_pixel_cols(center)) > min(_black_pixel_cols(left))


def test_svg_renders_ink_and_leaves_transparent_areas():
    import pytest
    from pylabelprinter.template import HAS_CAIROSVG

    if not HAS_CAIROSVG:
        pytest.skip("cairosvg not installed")

    yaml_svg = """
label:
  width: 20mm
  height: 20mm

elements:
  - type: svg
    left: 2mm
    top: 2mm
    width: 10mm
    height: 10mm
    data: |
      <svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">
      <rect x="10" y="10" width="80" height="80" fill="none" stroke="#000" stroke-width="8"/>
      </svg>
"""
    image = render_template(yaml_svg)
    cols = _black_pixel_cols(image)
    rows = _black_pixel_rows(image)

    # Tinte vorhanden und innerhalb der platzierten 10mm-Box (ab 2mm)
    assert cols and rows
    assert min(cols) >= mm_to_px(2) - 1
    assert max(cols) <= mm_to_px(12) + 1
    # Mitte des Rahmens ist transparent -> dort keine Tinte in der mittleren Zeile
    pixels = image.load()
    mid_y = mm_to_px(7)
    assert pixels[mm_to_px(7), mid_y] == 255


def test_substitution_ignores_css_braces_in_svg():
    from pylabelprinter.template import _substitute_in_obj

    text = 'path style="{fill:black;fill-rule:nonzero}" id={serial} keep={unknown}'
    result = _substitute_in_obj(text, {"serial": "XYZ"})

    assert "{fill:black;fill-rule:nonzero}" in result  # CSS unverändert
    assert "id=XYZ" in result                          # Variable ersetzt
    assert "keep={unknown}" in result                  # Unbekanntes bleibt


def test_svg_src_resolved_relative_to_template(tmp_path, monkeypatch):
    import pytest
    from pylabelprinter.template import HAS_CAIROSVG

    if not HAS_CAIROSVG:
        pytest.skip("cairosvg not installed")

    tpl_dir = tmp_path / "labels"
    tpl_dir.mkdir()
    (tpl_dir / "box.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">'
        '<rect x="10" y="10" width="80" height="80" fill="#000"/></svg>'
    )
    (tpl_dir / "lbl.yaml").write_text(
        "label:\n  width: 20mm\n  height: 20mm\n"
        "elements:\n  - type: svg\n    left: 2mm\n    top: 2mm\n    width: 10mm\n    src: box.svg\n"
    )

    # Aus einem anderen CWD rendern -> darf nur klappen, wenn relativ zum Template aufgelöst wird
    monkeypatch.chdir(tmp_path)
    image = render_template(str(tpl_dir / "lbl.yaml"))

    assert _black_pixel_count(image) > 0


_CODE128_YAML = """
label: {width: 20mm, height: 10mm}
elements:
  - type: code128
    right: 2mm
    bottom: 3mm
    width: 16mm
    height: 4mm
    data: "{code}"
"""


def test_code128_substitution_integer_modules_and_quiet_zones():
    template = LabelTemplate.from_yaml(_CODE128_YAML)
    image = render_template(template, dpi=254, variables={"code": "1234"})

    # Start C, pairs 12/34, checksum 82, stop. The 160-dot box fits
    # two dots per module with 23 blank dots on either side.
    pattern = "11010011100" "10110011100" "10001011000" "10010011110" "1100011101011"
    bars = b"".join(b"\x00\x00" if bit == "1" else b"\xff\xff" for bit in pattern)
    expected_row = b"\xff" * 43 + bars + b"\xff" * 43
    assert image.size == (200, 100)
    assert image.crop((0, 30, 200, 70)).tobytes() == expected_row * 40
    assert image.crop((0, 0, 200, 30)).getextrema() == (255, 255)
    assert image.crop((0, 70, 200, 100)).getextrema() == (255, 255)


def test_code128_rotates_pixels_and_positions_rotated_box():
    horizontal = _CODE128_YAML.replace("16mm", "16.1mm")
    vertical = horizontal.replace("height: 10mm", "height: 23mm").replace(
        'data: "{code}"', 'data: "{code}"\n    rotate: 90'
    )
    source = render_template(horizontal, dpi=254, variables={"code": "1234"})
    result = render_template(vertical, dpi=254, variables={"code": "1234"})
    expected = source.crop((19, 30, 180, 70)).transpose(Image.Transpose.ROTATE_90)
    assert result.crop((140, 39, 180, 200)).tobytes() == expected.tobytes()
    assert min(_black_pixel_rows(result)) == 39 + 24
    assert max(_black_pixel_rows(result)) == 199 - 23

    crossing = LabelTemplate.from_yaml(vertical + """
  - type: line
    start: {x: 14mm, y: 6mm}
    end: {x: 17mm, y: 6mm}
""")
    with pytest.raises(ValueError, match="quiet zones must remain blank"):
        render_template(crossing, dpi=254, variables={"code": "1234"})


def test_code128_width_must_include_quiet_zones():
    minimum = _CODE128_YAML.replace("16mm", "7.7mm")
    assert _black_pixel_cols(render_template(minimum, dpi=254, variables={"code": "1234"}))
    too_narrow = minimum.replace("7.7mm", "7.6mm")
    with pytest.raises(ValueError, match=r"too narrow.*76 pixels.*at least 77 pixels"):
        render_template(too_narrow, dpi=254, variables={"code": "1234"})


def test_code128_box_cannot_extend_past_the_label():
    clipped = _CODE128_YAML.replace("right: 2mm", "right: 5mm")
    with pytest.raises(ValueError, match="must fit on the label"):
        render_template(clipped, dpi=254, variables={"code": "1234"})


def test_code128_later_elements_cannot_mark_quiet_zones():
    template = LabelTemplate.from_yaml(_CODE128_YAML + """
  - type: line
    start: {x: 3mm, y: 3mm}
    end: {x: 3mm, y: 7mm}
""")
    with pytest.raises(ValueError, match="quiet zones must remain blank"):
        render_template(template, dpi=254, variables={"code": "1234"})


@pytest.mark.parametrize("data, message", [("", "non-empty 'data'"), ("漢", "Invalid Code128 data")])
def test_code128_rejects_invalid_data(data, message):
    with pytest.raises(ValueError, match=message):
        render_template(_CODE128_YAML, dpi=254, variables={"code": data})


def test_code128_missing_dependency_has_install_hint(monkeypatch):
    monkeypatch.setitem(sys.modules, "barcode", None)
    with pytest.raises(ImportError, match=r'pip install "pylabelprinter\[code128\]"'):
        render_template(_CODE128_YAML, dpi=254, variables={"code": "1234"})
    assert _black_pixel_count(render_template("elements: [{type: text, text: Demo}]")) > 0


_BUNDLED_FONTS = Path(template_module.__file__).parent / "fonts"
_FONT_REGULAR = _BUNDLED_FONTS / "DejaVuSans.ttf"
_FONT_BOLD = _BUNDLED_FONTS / "DejaVuSans-Bold.ttf"
_FONT_YAML = """
label: {width: 25mm, height: 10mm}
elements:
  - {type: text, size: 3mm, text: Muster}
"""


def test_text_selects_exact_face_per_element_and_map_precedes_directory(tmp_path):
    shutil.copyfile(_FONT_REGULAR, tmp_path / "heavy.ttf")
    shutil.copyfile(_FONT_REGULAR, tmp_path / "light.ttf")
    custom = LabelTemplate.from_yaml("""
label: {width: 25mm, height: 20mm}
elements:
  - {type: text, size: 3mm, text: Muster, font: heavy}
  - {type: text, size: 3mm, text: Muster, font: light, bold: true, top: 10mm}
""")
    image = render_template(custom, dpi=254, font_map={"heavy": _FONT_BOLD}, font_dir=tmp_path)
    regular = render_template(_FONT_YAML, dpi=254)
    bold = render_template(_FONT_YAML.replace("text: Muster", "text: Muster, bold: true"), dpi=254)
    assert image.crop((0, 0, 250, 100)).tobytes() == bold.tobytes()
    assert image.crop((0, 100, 250, 200)).tobytes() == regular.tobytes()
    assert bold.tobytes() != regular.tobytes()


@pytest.mark.parametrize("font_id", ["../outside", "/etc/passwd", "DejaVuSans.ttf", "a\\b"])
def test_text_rejects_path_like_font_ids(font_id, tmp_path):
    custom = LabelTemplate.from_yaml(_FONT_YAML.replace("text: Muster", "text: Muster, font: '{id}'"))
    with pytest.raises(ValueError, match="Invalid font ID.*not a path"):
        render_template(custom, variables={"id": font_id}, font_dir=tmp_path)


def test_font_directory_does_not_load_symlink_to_outside(tmp_path):
    (tmp_path / "outside.ttf").symlink_to(_FONT_BOLD)
    custom = _FONT_YAML.replace("text: Muster", "text: Muster, font: outside")
    with pytest.raises(ValueError, match="Unknown font ID 'outside'"):
        render_template(custom, font_dir=tmp_path)


def test_print_template_accepts_trusted_font_map():
    printer = SimpleNamespace(dpi=254, print_image=Mock())
    custom = _FONT_YAML.replace("text: Muster", "text: Muster, font: heavy")
    print_template(printer, custom, copies=2, font_map={"heavy": _FONT_BOLD})
    printer.print_image.assert_called_once()
    image, label = printer.print_image.call_args.args
    assert image.size == label.get_size_dots(printer.dpi)
    assert image.tobytes() == render_template(
        _FONT_YAML.replace("text: Muster", "text: Muster, bold: true"), dpi=printer.dpi
    ).tobytes()
    assert printer.print_image.call_args.kwargs == {"copies": 2, "density": None}


def test_template_cli_font_dir(tmp_path, monkeypatch):
    from pylabelprinter import __main__ as cli

    shutil.copyfile(_FONT_BOLD, tmp_path / "heavy.ttf")
    yaml_path = tmp_path / "label.yaml"
    yaml_path.write_text(_FONT_YAML.replace("text: Muster", "text: Muster, font: heavy"))
    output = tmp_path / "out.png"
    cmd = ["pylabelprinter", "--model", "M221"]
    options = ["--font-dir", str(tmp_path)]
    monkeypatch.setattr(sys, "argv", cmd + ["render-template", str(yaml_path), str(output)] + options)
    assert cli.main() == 0
    with Image.open(output) as image:
        pixels = image.tobytes()
    expected = render_template(_FONT_YAML.replace("text: Muster", "text: Muster, bold: true"))
    assert pixels == expected.tobytes()

    print_image = Mock()
    monkeypatch.setattr(cli, "_do_print", print_image)
    monkeypatch.setattr(sys, "argv", cmd + ["print-template", str(yaml_path)] + options)
    assert cli.main() == 0
    print_image.assert_called_once()
    assert print_image.call_args.args[1].tobytes() == pixels
