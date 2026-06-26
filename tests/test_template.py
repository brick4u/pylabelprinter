from pylabelprinter.template import mm_to_px, render_template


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
      EBRC3025
      490024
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
