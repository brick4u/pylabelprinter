"""
Template-Engine für Label-Definition via YAML.

Unterstützte Elemente:
- text: Text mit Größe und Positionierung
    - optional `baseline: true`, um `top`/`bottom` als Text-Baseline zu interpretieren
- line: Linie mit Start-/Endpunkt und Dicke
- qrcode: QR-Code mit Größe und Daten
- code128: Code 128 mit ganzzahligen Modulen und Ruhezonen
- svg: SVG-Grafik (inline via `data:` oder Datei via `src:`), benötigt cairosvg
"""

import io
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple, Union

import yaml
from PIL import Image, ImageDraw, ImageFont

# Optionale Imports für Barcodes
try:
    import qrcode
    HAS_QRCODE = True
except ImportError:
    HAS_QRCODE = False

# Optionaler Import für SVG-Rendering
try:
    import cairosvg
    HAS_CAIROSVG = True
except ImportError:
    HAS_CAIROSVG = False


@dataclass
class LabelTemplate:
    """Geparste Label-Template Definition."""
    width_mm: float
    height_mm: float
    elements: List[Dict[str, Any]]
    # Basisverzeichnis zum Auflösen relativer Pfade (z.B. svg `src:`).
    # None, wenn das Template nicht aus einer Datei geladen wurde.
    base_dir: Optional[Path] = None

    @classmethod
    def from_data(cls, data: Dict[str, Any]) -> "LabelTemplate":
        """Erzeuge Template aus geparsten YAML-Daten."""
        label = data.get("label", {}) if isinstance(data, dict) else {}
        width = parse_dimension(label.get("width", "40mm"))
        height = parse_dimension(label.get("height", "30mm"))
        elements = data.get("elements", []) if isinstance(data, dict) else []
        return cls(width_mm=width, height_mm=height, elements=elements)
    
    @classmethod
    def from_yaml(cls, yaml_content: str, variables: Optional[Dict[str, Any]] = None) -> "LabelTemplate":
        """Parse YAML-String zu LabelTemplate."""
        data = yaml.safe_load(yaml_content)
        if variables:
            data = _substitute_in_obj(data, variables)
        return cls.from_data(data)
    
    @classmethod
    def from_file(cls, path: Union[str, Path], variables: Optional[Dict[str, Any]] = None) -> "LabelTemplate":
        """Lade Template aus YAML-Datei."""
        path = Path(path)
        with open(path, "r", encoding="utf-8") as f:
            tpl = cls.from_yaml(f.read(), variables=variables)
        tpl.base_dir = path.resolve().parent
        return tpl


def parse_dimension(value: Union[str, int, float]) -> float:
    """Parse Dimension mit Einheit (z.B. '40mm', '2.5mm') zu mm."""
    if isinstance(value, (int, float)):
        return float(value)
    
    match = re.match(r"^([\d.]+)\s*(mm|pt|px)?$", str(value).strip())
    if not match:
        raise ValueError(f"Invalid dimension: {value}")
    
    num = float(match.group(1))
    unit = match.group(2) or "mm"
    
    if unit == "mm":
        return num
    elif unit == "pt":
        return num * 25.4 / 72  # 72pt = 1 inch
    elif unit == "px":
        return num * 25.4 / 203  # Assuming 203 DPI
    
    return num


def mm_to_px(mm: float, dpi: int = 203) -> int:
    """Konvertiere mm zu Pixel."""
    return int(mm * dpi / 25.4)


# Nur einfache {name}-Platzhalter ersetzen; CSS-/SVG-Klammern (mit : oder ;)
# bleiben dadurch unangetastet.
_VARIABLE_RE = re.compile(r"\{(\w+)\}")


def _substitute_in_obj(value: Any, variables: Dict[str, Any]) -> Any:
    """Ersetze Variablen rekursiv in Strings innerhalb von Datenstrukturen."""
    if isinstance(value, str):
        return _VARIABLE_RE.sub(
            lambda m: str(variables[m.group(1)]) if m.group(1) in variables else m.group(0),
            value,
        )
    if isinstance(value, list):
        return [_substitute_in_obj(v, variables) for v in value]
    if isinstance(value, dict):
        return {k: _substitute_in_obj(v, variables) for k, v in value.items()}
    return value


class TemplateRenderer:
    """Rendert ein LabelTemplate zu einem PIL Image."""
    
    def __init__(
        self,
        dpi: int = 203,
        *,
        font_map: Optional[Mapping[str, Union[str, Path]]] = None,
        font_dir: Optional[Union[str, Path]] = None,
    ):
        self.dpi = dpi
        self._font_map = dict(font_map) if font_map is not None else {}
        self._font_dir = Path(font_dir).resolve() if font_dir is not None else None
        self._font_cache: Dict[Tuple[int, bool, Optional[str]], ImageFont.FreeTypeFont] = {}
    
    def render(self, template: LabelTemplate) -> Image.Image:
        """Rendere Template zu PIL Image."""
        # Bildgröße berechnen
        width_px = mm_to_px(template.width_mm, self.dpi)
        height_px = mm_to_px(template.height_mm, self.dpi)
        
        # Weißes Bild erstellen
        image = Image.new("L", (width_px, height_px), 255)
        draw = ImageDraw.Draw(image)
        quiet_zones = []

        # Elemente rendern
        for element in template.elements:
            element_type = element.get("type", "").lower()
            
            if element_type == "text":
                self._render_text(image, draw, element, template)
            elif element_type == "line":
                self._render_line(draw, element)
            elif element_type == "qrcode":
                self._render_qrcode(image, element, template)
            elif element_type == "code128":
                quiet_zones.extend(self._render_code128(image, element, template))
            elif element_type == "svg":
                self._render_svg(image, element, template)
            else:
                raise ValueError(f"Unknown element type: {element_type}")

        for zone in quiet_zones:
            if image.crop(zone).getextrema() != (255, 255):
                raise ValueError("Code128 quiet zones must remain blank; check overlapping elements")
        return image
    
    def _get_position(
        self, 
        element: Dict[str, Any], 
        template: LabelTemplate,
        element_width_px: int = 0,
        element_height_px: int = 0,
    ) -> Tuple[int, int]:
        """Berechne Pixel-Position aus left/right/top/bottom."""
        label_width_px = mm_to_px(template.width_mm, self.dpi)
        label_height_px = mm_to_px(template.height_mm, self.dpi)
        
        # X-Position
        if "left" in element:
            x = mm_to_px(parse_dimension(element["left"]), self.dpi)
        elif "right" in element:
            right = mm_to_px(parse_dimension(element["right"]), self.dpi)
            x = label_width_px - right - element_width_px
        else:
            x = 0
        
        # Y-Position (Koordinatensystem: top=0)
        if "top" in element:
            y = mm_to_px(parse_dimension(element["top"]), self.dpi)
        elif "bottom" in element:
            bottom = mm_to_px(parse_dimension(element["bottom"]), self.dpi)
            y = label_height_px - bottom - element_height_px
        else:
            y = 0
        
        return x, y
    
    def _get_bundled_font_path(self) -> str:
        """Pfad zur mitgelieferten DejaVu Sans Schrift."""
        import os
        return os.path.join(os.path.dirname(__file__), "fonts", "DejaVuSans.ttf")
    
    def _resolve_font_id(self, font_id: str) -> Path:
        if font_id in self._font_map:
            return Path(self._font_map[font_id])

        if self._font_dir is not None:
            for ext in (".ttf", ".otf"):
                path = (self._font_dir / (font_id + ext)).resolve()
                if self._font_dir in path.parents and path.is_file():
                    return path

        raise ValueError(f"Unknown font ID {font_id!r}; configure font_map or font_dir")

    def _get_font(
        self, size_mm: float, bold: bool = False, font_id: Optional[str] = None
    ) -> ImageFont.FreeTypeFont:
        """Hole oder erstelle Font für gegebene Größe in mm."""
        size_px = mm_to_px(size_mm, self.dpi)
        if font_id is not None and (
            not isinstance(font_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", font_id)
        ):
            raise ValueError(f"Invalid font ID {font_id!r}; use a symbolic ID, not a path")

        cache_key = (size_px, bold if font_id is None else False, font_id)
        if cache_key in self._font_cache:
            return self._font_cache[cache_key]

        if font_id is not None:
            path = self._resolve_font_id(font_id)
            try:
                # Passing a file, not a name, prevents Pillow's system font lookup.
                with path.open("rb") as font_file:
                    font = ImageFont.truetype(font_file, size_px)
            except OSError as exc:
                raise ValueError(f"Cannot load font for ID {font_id!r}: {exc}") from exc
            self._font_cache[cache_key] = font
            return font

        # Zuerst: Mitgelieferte Schrift
        import os
        bundled_font = os.path.join(
            os.path.dirname(__file__), 
            "fonts", 
            "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
        )
        
        font_paths = [bundled_font]
        
        # Fallback: System-Fonts
        font_paths.extend([
            # DejaVu (Debian/Ubuntu)
            "/usr/share/fonts/TTF/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            # Noto (weit verbreitet)
            "/usr/share/fonts/noto/NotoSans-Regular.ttf",
            # Liberation (RHEL/Fedora)
            "/usr/share/fonts/liberation/LiberationSans-Regular.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        ])
        
        font = None
        for path in font_paths:
            try:
                font = ImageFont.truetype(path, size_px)
                break
            except (OSError, IOError):
                continue
        
        if font is None:
            raise RuntimeError(
                f"No font found. Install a TrueType font like 'ttf-dejavu' or 'noto-fonts'. "
                f"Searched paths: {font_paths}"
            )
        
        self._font_cache[cache_key] = font
        return font
    
    def _render_text(
        self, 
        image: Image.Image, 
        draw: ImageDraw.ImageDraw, 
        element: Dict[str, Any],
        template: LabelTemplate,
    ) -> None:
        """Rendere Text-Element."""
        text = str(element.get("text", ""))
        size_mm = parse_dimension(element.get("size", "3mm"))
        use_baseline = bool(element.get("baseline", False))
        bold = bool(element.get("bold", False))
        align = str(element.get("align", "left")).lower()
        rotate = int(element.get("rotate", 0)) % 360
        is_multiline = "\n" in text

        font = self._get_font(size_mm, bold, element.get("font"))

        if rotate != 0:
            text_image, _, _ = self._build_text_image(
                text,
                font,
                align,
                is_multiline,
                element,
            )
            self._render_text_rotated(
                image, element, template, text_image, rotate
            )
            return

        anchor = "ls" if use_baseline else None
        bbox_fn = draw.multiline_textbbox if is_multiline else draw.textbbox
        draw_fn = draw.multiline_text if is_multiline else draw.text
        align_kwargs: Dict[str, Any] = {"align": align} if is_multiline else {}

        bbox_kwargs: Dict[str, Any] = {"font": font, **align_kwargs}
        if anchor is not None:
            bbox_kwargs["anchor"] = anchor
        bbox = bbox_fn((0, 0), text, **bbox_kwargs)
        text_width = bbox[2] - bbox[0]
        text_height = bbox[3] - bbox[1]

        layout_width = text_width
        if "width" in element:
            layout_width = max(
                text_width,
                mm_to_px(parse_dimension(element["width"]), self.dpi),
            )

        # Position berechnen
        x, y = self._get_position(element, template, layout_width, text_height)

        if align == "center":
            x += (layout_width - text_width) // 2
        elif align == "right":
            x += layout_width - text_width

        if use_baseline and "top" in element:
            y = mm_to_px(parse_dimension(element["top"]), self.dpi)
        elif use_baseline and "bottom" in element:
            label_height_px = mm_to_px(template.height_mm, self.dpi)
            bottom = mm_to_px(parse_dimension(element["bottom"]), self.dpi)
            y = label_height_px - bottom - bbox[3]
        elif not use_baseline:
            x -= bbox[0]
            y -= bbox[1]

        draw_kwargs: Dict[str, Any] = {"fill": 0, "font": font, **align_kwargs}
        if anchor is not None:
            draw_kwargs["anchor"] = anchor
        draw_fn((x, y), text, **draw_kwargs)

    def _build_text_image(
        self,
        text: str,
        font: ImageFont.FreeTypeFont,
        align: str,
        is_multiline: bool,
        element: Dict[str, Any],
    ) -> Tuple[Image.Image, int, int]:
        """Render text into an intermediate image.

        If `width` is provided on the element, text is aligned within that box.
        """
        measure = ImageDraw.Draw(Image.new("L", (1, 1), 255))
        bbox_fn = measure.multiline_textbbox if is_multiline else measure.textbbox
        draw_fn_name = "multiline_text" if is_multiline else "text"
        align_kwargs: Dict[str, Any] = {"align": align} if is_multiline else {}

        bbox = bbox_fn((0, 0), text, font=font, **align_kwargs)
        natural_width = max(1, int(round(bbox[2] - bbox[0])))
        natural_height = max(1, int(round(bbox[3] - bbox[1])))

        box_width = natural_width
        if "width" in element:
            box_width = max(
                natural_width,
                mm_to_px(parse_dimension(element["width"]), self.dpi),
            )

        text_image = Image.new("L", (box_width, natural_height), 255)
        text_draw = ImageDraw.Draw(text_image)
        draw_fn = getattr(text_draw, draw_fn_name)

        if align == "center":
            draw_x = (box_width - natural_width) // 2 - bbox[0]
        elif align == "right":
            draw_x = box_width - natural_width - bbox[0]
        else:
            draw_x = -bbox[0]
        draw_y = -bbox[1]

        draw_fn((draw_x, draw_y), text, fill=0, font=font, **align_kwargs)
        return text_image, box_width, natural_height

    def _render_text_rotated(
        self,
        image: Image.Image,
        element: Dict[str, Any],
        template: LabelTemplate,
        text_image: Image.Image,
        rotate: int,
    ) -> None:
        """Rendere gedrehten Text: erst in natürlicher Ausrichtung zeichnen,
        dann drehen, dann anhand der gedrehten Bounding-Box positionieren.

        `rotate` ist gegen den Uhrzeigersinn (90 = von unten nach oben lesbar).
        """
        # 1. Drehen (expand=True tauscht Breite/Höhe bei 90/270)
        rotated = text_image.rotate(rotate, expand=True, fillcolor=255)
        rot_w, rot_h = rotated.size

        # 2. Anhand gedrehter Box positionieren und nur die Tinte einblenden
        x, y = self._get_position(element, template, rot_w, rot_h)
        mask = rotated.point(lambda p: 255 - p)
        image.paste(0, (x, y), mask)

    def _render_line(
        self,
        draw: ImageDraw.ImageDraw,
        element: Dict[str, Any],
    ) -> None:
        """Rendere Linien-Element."""
        start = element.get("start", {})
        end = element.get("end", {})

        if not isinstance(start, dict) or not isinstance(end, dict):
            raise ValueError("Line element requires 'start' and 'end' objects")
        if "x" not in start or "y" not in start or "x" not in end or "y" not in end:
            raise ValueError("Line element requires start.x, start.y, end.x, end.y")

        x1 = mm_to_px(parse_dimension(start["x"]), self.dpi)
        y1 = mm_to_px(parse_dimension(start["y"]), self.dpi)
        x2 = mm_to_px(parse_dimension(end["x"]), self.dpi)
        y2 = mm_to_px(parse_dimension(end["y"]), self.dpi)
        width = max(1, mm_to_px(parse_dimension(element.get("width", "1px")), self.dpi))

        draw.line((x1, y1, x2, y2), fill=0, width=width)
    
    def _render_qrcode(
        self, 
        image: Image.Image, 
        element: Dict[str, Any],
        template: LabelTemplate,
    ) -> None:
        """Rendere QR-Code Element."""
        if not HAS_QRCODE:
            raise ImportError("qrcode library required: pip install qrcode[pil]")
        
        data = str(element.get("data", ""))
        
        # Größe
        width_mm = parse_dimension(element.get("width", "10mm"))
        height_mm = parse_dimension(element.get("height", width_mm))
        width_px = mm_to_px(width_mm, self.dpi)
        height_px = mm_to_px(height_mm, self.dpi)
        
        # QR-Code generieren
        qr = qrcode.QRCode(
            version=1,
            error_correction=qrcode.constants.ERROR_CORRECT_M,
            box_size=10,
            border=0,
        )
        qr.add_data(data)
        qr.make(fit=True)
        
        qr_image = qr.make_image(fill_color="black", back_color="white")
        qr_image = qr_image.convert("L")
        qr_image = qr_image.resize((width_px, height_px), Image.Resampling.NEAREST)
        
        # Position berechnen
        x, y = self._get_position(element, template, width_px, height_px)

        # QR-Code einfügen
        image.paste(qr_image, (x, y))

    def _render_code128(
        self,
        image: Image.Image,
        element: Dict[str, Any],
        template: LabelTemplate,
    ) -> Tuple[Tuple[int, int, int, int], Tuple[int, int, int, int]]:
        """Rendere Code 128 direkt in Druckerpixeln und gib die Ruhezonen zurück."""
        try:
            from barcode import Code128
            from barcode.errors import BarcodeError
        except ImportError as exc:
            raise ImportError(
                'python-barcode required for Code128 elements: pip install "pylabelprinter[code128]"'
            ) from exc

        data = element.get("data")
        if data is None or data == "":
            raise ValueError("Code128 element requires non-empty 'data'")
        if "width" not in element:
            raise ValueError("Code128 element requires 'width' including quiet zones")
        width_px = mm_to_px(parse_dimension(element["width"]), self.dpi)
        height_px = mm_to_px(parse_dimension(element.get("height", "10mm")), self.dpi)
        if height_px < 1:
            raise ValueError("Code128 height must be at least one pixel")

        try:
            (pattern,) = Code128(str(data)).build()
        except BarcodeError as exc:
            raise ValueError(f"Invalid Code128 data: {exc}") from exc

        # Code 128 needs at least 10 modules of blank space on each side.
        quiet_zone_modules = 10
        min_width = len(pattern) + 2 * quiet_zone_modules
        module_px = width_px // min_width
        if module_px < 1:
            raise ValueError(
                f"Code128 width is too narrow: {width_px} pixels at {self.dpi} DPI; "
                f"need at least {min_width} pixels including quiet zones"
            )

        rotate = str(element.get("rotate", 0))
        if rotate not in ("0", "90", "180", "270"):
            raise ValueError("Code128 rotate must be 0, 90, 180 or 270 degrees")
        vertical = rotate in ("90", "270")
        box_w, box_h = (height_px, width_px) if vertical else (width_px, height_px)
        x, y = self._get_position(element, template, box_w, box_h)
        if x < 0 or y < 0 or x + box_w > image.width or y + box_h > image.height:
            raise ValueError("Code128 box, including its quiet zones, must fit on the label")

        bars = bytes(0 if module == "1" else 255 for module in pattern for _ in range(module_px))
        whitespace = width_px - len(bars)
        left = whitespace // 2
        right = whitespace - left
        row = b"\xff" * left + bars + b"\xff" * right
        barcode_image = Image.frombytes("L", (width_px, height_px), row * height_px)
        if rotate != "0":
            transpose = getattr(Image, "Transpose", Image)
            barcode_image = barcode_image.transpose(getattr(transpose, f"ROTATE_{rotate}"))
        image.paste(barcode_image, (x, y))

        # Rotating 90° or 180° reverses the order of the modules along the new scan axis.
        quiet_px = quiet_zone_modules * module_px
        bar_start = right if rotate in ("90", "180") else left
        bar_end = bar_start + len(bars)
        if vertical:
            return (
                (x, y + bar_start - quiet_px, x + box_w, y + bar_start),
                (x, y + bar_end, x + box_w, y + bar_end + quiet_px),
            )
        return (
            (x + bar_start - quiet_px, y, x + bar_start, y + box_h),
            (x + bar_end, y, x + bar_end + quiet_px, y + box_h),
        )

    def _render_svg(
        self,
        image: Image.Image,
        element: Dict[str, Any],
        template: LabelTemplate,
    ) -> None:
        """Rendere SVG-Element.

        SVG-Quelle entweder inline via `data:` oder als Dateipfad via `src:`.
        Nur die deckenden, dunklen Bereiche werden als Tinte eingeblendet;
        transparente/weiße Flächen lassen den Hintergrund unberührt.
        """
        if not HAS_CAIROSVG:
            raise ImportError("cairosvg library required for SVG elements: pip install cairosvg")

        if "data" in element:
            svg_source = str(element["data"]).encode("utf-8")
        elif "src" in element:
            src_path = Path(element["src"])
            # Relative Pfade werden relativ zum Template-Verzeichnis aufgelöst
            if not src_path.is_absolute() and template.base_dir is not None:
                src_path = template.base_dir / src_path
            with open(src_path, "rb") as f:
                svg_source = f.read()
        else:
            raise ValueError("SVG element requires 'data' (inline) or 'src' (file path)")

        # Größe
        width_mm = parse_dimension(element.get("width", "10mm"))
        height_mm = parse_dimension(element.get("height", width_mm))
        width_px = mm_to_px(width_mm, self.dpi)
        height_px = mm_to_px(height_mm, self.dpi)

        # SVG zu PNG rastern (transparenter Hintergrund)
        png_bytes = cairosvg.svg2png(
            bytestring=svg_source,
            output_width=width_px,
            output_height=height_px,
        )
        svg_img = Image.open(io.BytesIO(png_bytes)).convert("RGBA")

        # Tinte = deckend UND dunkel; Position anhand der Box
        x, y = self._get_position(element, template, width_px, height_px)
        ink = svg_img.convert("L").point(lambda p: 255 - p)
        alpha = svg_img.getchannel("A")
        mask = Image.composite(ink, Image.new("L", svg_img.size, 0), alpha)
        image.paste(0, (x, y), mask)


def render_template(
    template: Union[str, Path, LabelTemplate],
    dpi: int = 203,
    variables: Optional[Dict[str, Any]] = None,
    *,
    font_map: Optional[Mapping[str, Union[str, Path]]] = None,
    font_dir: Optional[Union[str, Path]] = None,
) -> Image.Image:
    """Rendere Template zu PIL Image.
    
    Args:
        template: YAML-String, Dateipfad, oder LabelTemplate-Objekt
        dpi: Auflösung für Rendering
        variables: Werte für YAML-Platzhalter
        font_map: Vertrauenswürdige Zuordnung von Schrift-IDs zu Dateien
        font_dir: Vertrauenswürdiges Verzeichnis für Schriftdateien

    Returns:
        PIL Image im Grayscale-Modus
    """
    if isinstance(template, LabelTemplate):
        if variables:
            elements = _substitute_in_obj(template.elements, variables)
            tpl = LabelTemplate(
                width_mm=template.width_mm,
                height_mm=template.height_mm,
                elements=elements,
                base_dir=template.base_dir,
            )
        else:
            tpl = template
    elif isinstance(template, Path) or (isinstance(template, str) and Path(template).exists()):
        tpl = LabelTemplate.from_file(template, variables=variables)
    else:
        tpl = LabelTemplate.from_yaml(template, variables=variables)
    
    renderer = TemplateRenderer(dpi=dpi, font_map=font_map, font_dir=font_dir)
    return renderer.render(tpl)


def print_template(
    printer,
    template: Union[str, Path, LabelTemplate],
    copies: int = 1,
    density=None,
    variables: Optional[Dict[str, Any]] = None,
    *,
    font_map: Optional[Mapping[str, Union[str, Path]]] = None,
    font_dir: Optional[Union[str, Path]] = None,
) -> None:
    """Rendere und drucke ein Template.
    
    Args:
        printer: Geöffnete Printer-Instanz
        template: YAML-String, Dateipfad, oder LabelTemplate-Objekt
        copies: Anzahl Kopien
        density: Optionale Druckdichte
        variables: Werte für YAML-Platzhalter
        font_map: Vertrauenswürdige Zuordnung von Schrift-IDs zu Dateien
        font_dir: Vertrauenswürdiges Verzeichnis für Schriftdateien
    """
    from .label import Label
    
    # Template laden/parsen
    if isinstance(template, LabelTemplate):
        if variables:
            elements = _substitute_in_obj(template.elements, variables)
            tpl = LabelTemplate(
                width_mm=template.width_mm,
                height_mm=template.height_mm,
                elements=elements,
                base_dir=template.base_dir,
            )
        else:
            tpl = template
    elif isinstance(template, Path) or (isinstance(template, str) and Path(template).exists()):
        tpl = LabelTemplate.from_file(template, variables=variables)
    else:
        tpl = LabelTemplate.from_yaml(template, variables=variables)
    
    # Label erstellen
    label = Label(tpl.width_mm, tpl.height_mm)
    
    # Rendern
    renderer = TemplateRenderer(dpi=printer.dpi, font_map=font_map, font_dir=font_dir)
    image = renderer.render(tpl)
    
    # Drucken
    printer.print_image(image, label, copies=copies, density=density)
