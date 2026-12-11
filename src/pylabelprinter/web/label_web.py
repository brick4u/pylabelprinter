#!/usr/bin/env python3
"""Loopback label editor for native pylabelprinter 0.4 templates."""

import argparse
import hmac
from hashlib import sha256
import io
import json
import logging
import math
import os
from pathlib import Path
import re
import resource
import secrets
import stat
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from xml.etree import ElementTree as ET

import yaml


ASSETS = Path(__file__).resolve().parent
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
SVG_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_. -]{0,119}\.svg", re.I)
DIM = re.compile(r"([0-9]+(?:\.[0-9]*)?|\.[0-9]+)\s*(mm|px|pt)?")
VARIABLE = re.compile(r"\{\w+\}")
YAML_LIMIT = 128 * 1024
SVG_LIMIT = 32 * 1024
FONT_LIMIT = 2 * 1024 * 1024
JSON_LIMIT = 3 * YAML_LIMIT
MAX_TEMPLATES = 100
MAX_FONTS = 24
SAMPLE = "DEMO0000000001"
FONT_SAMPLE = "Aa Bb Cc 0123456789"
DPI = 203


class Problem(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class NativeLoader(yaml.SafeLoader):
    def __init__(self, stream):
        super().__init__(stream)
        self.depth = 0
        self.nodes = 0

    def compose_node(self, parent, index):
        event = self.peek_event()
        if getattr(event, "anchor", None) is not None:
            raise Problem("YAML anchors and aliases are not supported.")
        self.nodes += 1
        self.depth += 1
        if self.depth > 10 or self.nodes > 3000:
            raise Problem("The YAML document is too complex.")
        try:
            return super().compose_node(parent, index)
        finally:
            self.depth -= 1

    def construct_mapping(self, node, deep=False):
        if not isinstance(node, yaml.MappingNode):
            raise Problem("Expected a YAML mapping.")
        result = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key in result:
                raise Problem("YAML keys must be unique strings.")
            result[key] = self.construct_object(value_node, deep=deep)
        return result


def require_object(value, allowed, where):
    if not isinstance(value, dict) or set(value).difference(allowed):
        raise Problem(f"Invalid or unsupported fields in {where}.")
    return value


def dimension(value, low=0, high=150, dpi=DPI):
    if type(value) in (float, int):
        try:
            mm = float(value)
        except OverflowError:
            raise Problem("Dimension is out of range.") from None
    elif isinstance(value, str) and len(value) <= 24 and (match := DIM.fullmatch(value.strip())):
        mm = float(match[1]) * {None: 1, "mm": 1, "pt": 25.4 / 72, "px": 25.4 / 203}[match[2]]
    else:
        raise Problem("Use a nonnegative dimension in mm, px or pt.")
    if not math.isfinite(mm) or not low <= mm <= high:
        raise Problem(f"Dimension must be between {low:.3g} and {high} mm.")
    if low and int(mm * dpi / 25.4) < 1:
        raise Problem("Dimension must be at least one printer pixel.")
    return mm


def read_regular(path, limit):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise Problem("Expected a regular file.")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise Problem("File exceeds the size limit.", 413)
    return data


SVG_NS = "{http://www.w3.org/2000/svg}"
SVG_TAGS = set("svg g defs path rect circle ellipse line polyline polygon title desc".split())
SVG_GEOMETRY = set("x y x1 y1 x2 y2 cx cy r rx ry width height viewBox points transform d enable-background".split())
SVG_PAINT = set("fill fill-rule fill-opacity stroke stroke-width stroke-linecap stroke-linejoin stroke-miterlimit stroke-opacity stroke-dasharray stroke-dashoffset opacity clip-rule display visibility color".split())
SVG_META = set("version id featureKey role aria-label preserveAspectRatio baseProfile".split()) | {"{http://www.w3.org/XML/1998/namespace}space"}
SVG_WORDS = re.compile(r"matrix|translate|scale|rotate|skewX|skewY|new|none|px|pt|mm|cm|in|em|ex|pc")
SVG_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
SVG_PAINT_VALUE = re.compile(r"[\w# .,%+\-]+|(?:rgb|rgba)\([0-9.%+\-, ]+\)", re.ASCII)


def safe_paint(key, value):
    if key not in SVG_PAINT or not SVG_PAINT_VALUE.fullmatch(value) or len(value) > 160:
        raise Problem("SVG style contains unsupported paint or references.")
    if value.startswith("#") and re.fullmatch(r"#[A-Fa-f0-9]{3,8}", value):
        return
    if any(abs(float(m[0])) > 10000 for m in SVG_NUMBER.finditer(value)):
        raise Problem("SVG paint values are out of range.")


def inspect_svg(raw):
    # CairoSVG accepts compressed SVG, CSS and references; this service only accepts
    # bounded UTF-8 XML containing inert geometry and a small set of paint attributes.
    if len(raw) > SVG_LIMIT:
        raise Problem("SVG exceeds 32 KiB.", 413)
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeError:
        raise Problem("SVG must use UTF-8.") from None
    declaration = re.match(r"\A<\?xml\s[^?]*\?>", text)
    if declaration:
        encoding = re.search(r"\bencoding\s*=\s*(['\"])([^'\"]+)\1", declaration[0], re.I)
        if encoding and encoding[2].lower() not in ("utf-8", "utf8"):
            raise Problem("SVG must use UTF-8.")
        text = text[declaration.end():]
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)|<\?|\x00", text, re.I) or VARIABLE.search(text):
        raise Problem("SVG declarations, entities and template substitutions are not allowed.")
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        raise Problem("Invalid SVG XML.") from None
    if root.tag not in ("svg", SVG_NS + "svg"):
        raise Problem("Expected an SVG document.")
    todo = [(root, 1)]
    count = 0
    while todo:
        node, depth = todo.pop()
        count += 1
        tag = node.tag[len(SVG_NS):] if node.tag.startswith(SVG_NS) else node.tag
        if depth > 12 or count > 180 or tag not in SVG_TAGS or (tag == "svg" and depth != 1):
            raise Problem("SVG uses unsupported elements or is too complex.")
        for attr, value in node.attrib.items():
            if attr in SVG_META:
                if len(value) > 256 or not re.fullmatch(r"[\w., :;-]*", value):
                    raise Problem("Unsupported SVG metadata.")
            elif attr in SVG_GEOMETRY:
                remainder = SVG_NUMBER.sub("", value)
                if attr != "d":
                    remainder = SVG_WORDS.sub("", remainder)
                allowed = r"[MmZzLlHhVvCcSsQqTtAa\s,]*" if attr == "d" else r"[\s,%()]*"
                if not re.fullmatch(allowed, remainder) or any(
                    abs(float(m[0])) > 100000 for m in SVG_NUMBER.finditer(value)
                ):
                    raise Problem("Unsupported SVG geometry.")
            elif attr == "style":
                for declaration in value.split(";"):
                    if declaration.strip():
                        key, _, content = declaration.partition(":")
                        safe_paint(key.strip(), content.strip())
            else:
                safe_paint(attr, value)
        todo.extend((child, depth + 1) for child in node)
    return text


GEOMETRY = {"left", "right", "top", "bottom"}
ELEMENT_FIELDS = {
    "text": GEOMETRY | {"text", "size", "width", "font", "align", "baseline", "bold", "rotate"},
    "line": {"start", "end", "width"},
    "qrcode": GEOMETRY | {"data", "width", "height"},
    "code128": GEOMETRY | {"data", "width", "height", "rotate"},
    "svg": GEOMETRY | {"data", "src", "width", "height"},
}


def atomic_write(path, data, *, replace=True):
    fd, name = tempfile.mkstemp(prefix=".label-web-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            # Printer/controller and editor can run as different service users.
            os.fchmod(stream.fileno(), 0o644)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if replace:
            os.replace(name, path)
        else:
            try:
                # Publish a complete seed without overwriting an existing selection.
                os.link(name, path)
            except FileExistsError:
                return False
        dirfd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dirfd)
        finally:
            os.close(dirfd)
        return True
    finally:
        if os.path.exists(name):
            os.unlink(name)


class LocalAdapter:
    """Record an active template under data_dir without contacting a printer."""

    def __init__(self, data_dir):
        self.selection = Path(data_dir).resolve() / "active-label"
        self.selection.parent.mkdir(mode=0o755, parents=True, exist_ok=True)

    def active(self):
        try:
            return read_regular(self.selection, 4096)
        except FileNotFoundError:
            return b""

    def _select(self, template_path, *, replace):
        path = Path(template_path).resolve(strict=True)
        raw = (str(path) + "\n").encode("utf-8")
        if (path.suffix not in (".yaml", ".yml") or not path.is_file() or
                len(raw) > 4096 or any(char in str(path) for char in "\r\n\x00")):
            raise ValueError("Select a regular YAML template with a valid path.")
        return atomic_write(self.selection, raw, replace=replace)

    def activate(self, template_path):
        self._select(template_path, replace=True)

    def seed_default(self, template_path):
        """Persist a default YAML path only if selection is unset; return whether seeded."""
        if os.path.lexists(self.selection):
            return False
        return self._select(template_path, replace=False)


class Store:
    def __init__(self, templates, fonts, adapter, dpi=DPI, serial_groups=()):
        self.serial_groups = tuple(serial_groups)
        self.templates = Path(templates).resolve()
        self.fonts = Path(fonts).resolve()
        self.adapter = adapter if isinstance(adapter, LocalAdapter) else str(adapter)
        self.dpi = dpi
        self.lock = threading.RLock()
        self.render_slot = threading.BoundedSemaphore(2)
        for directory in (self.templates, self.fonts):
            directory.mkdir(mode=0o755, parents=True, exist_ok=True)

    def _catalog(self, root, extensions):
        return sorted({p.stem for p in root.iterdir() if p.suffix in extensions and ID.fullmatch(p.stem)
                       and not p.is_symlink() and p.is_file()})

    def list_templates(self):
        return self._catalog(self.templates, {".yaml", ".yml"})

    def list_fonts(self):
        return [name for name in self._catalog(self.fonts, {".ttf", ".otf"}) if self.find_font(name)]

    def template_path(self, name):
        if not isinstance(name, str) or not ID.fullmatch(name):
            raise Problem("Use 1–64 letters, digits, hyphens or underscores for the template ID.")
        yaml_path = self.templates / (name + ".yaml")
        yml_path = yaml_path.with_suffix(".yml")
        if not os.path.lexists(yaml_path) and os.path.lexists(yml_path):
            return yml_path
        return yaml_path

    @staticmethod
    def check_font_id(name):
        if not isinstance(name, str) or not ID.fullmatch(name):
            raise Problem("Use a symbolic font ID, not a path.")

    def font_files(self, name):
        self.check_font_id(name)
        for extension in (".ttf", ".otf"):
            path = self.fonts / (name + extension)
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISREG(info.st_mode):
                yield path, info.st_size

    def find_font(self, name):
        return next((path for path, size in self.font_files(name) if size <= FONT_LIMIT), None)

    @staticmethod
    def read_yaml(raw):
        if isinstance(raw, str):
            raw = raw.encode("utf-8")
        if len(raw) > YAML_LIMIT:
            raise Problem("YAML exceeds 128 KiB.", 413)
        try:
            return yaml.load(raw.decode("utf-8"), Loader=NativeLoader)
        except UnicodeError:
            raise Problem("YAML must use UTF-8.") from None
        except yaml.YAMLError as exc:
            mark = getattr(exc, "problem_mark", None)
            where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
            raise Problem(f"Invalid native YAML{where}.") from None

    def parse(self, raw, *, allow_svg_src=False):
        data = self.read_yaml(raw)
        self.validate(data, allow_svg_src=allow_svg_src)
        return data

    def validate(self, data, inline_svg=False, *, allow_svg_src=True):
        require_object(data, {"label", "elements"}, "template")
        size = require_object(data.get("label", {}), {"width", "height"}, "label")
        dimension(size.get("width", "40mm"), 1, dpi=self.dpi)
        dimension(size.get("height", "30mm"), 1, dpi=self.dpi)
        elements = data.get("elements", [])
        if not isinstance(elements, list) or len(elements) > 64:
            raise Problem("A template may have up to 64 elements.")
        normalized = []
        svg_total = 0
        for index, value in enumerate(elements, 1):
            try:
                kind = value.get("type") if isinstance(value, dict) else None
                if not isinstance(kind, str) or kind not in ELEMENT_FIELDS:
                    raise Problem("Choose a native element type: text, line, qrcode, code128 or svg.")
                elem = dict(require_object(value, ELEMENT_FIELDS[kind] | {"type"}, "element"))
                for key in GEOMETRY & elem.keys():
                    dimension(elem[key])
                if "width" in elem:
                    dimension(elem["width"], 0 if kind == "line" else .125, dpi=self.dpi)
                if "height" in elem:
                    dimension(elem["height"], .125, dpi=self.dpi)
                if "rotate" in elem:
                    angle = elem["rotate"]
                    if type(angle) is not int or not -360 <= angle <= 360 or (
                        kind == "code128" and angle not in (0, 90, 180, 270)
                    ):
                        raise Problem("Invalid rotation for this element.")
                if kind == "line":
                    for key in ("start", "end"):
                        point = require_object(elem.get(key), {"x", "y"}, key)
                        if set(point) != {"x", "y"}:
                            raise Problem("Line endpoints require x and y.")
                        dimension(point["x"])
                        dimension(point["y"])
                if kind == "text":
                    self.check_text(elem.get("text", ""), 320, max_lines=8)
                    dimension(elem.get("size", "3mm"), .125, 24, self.dpi)
                    if "font" in elem:
                        self.check_font_id(elem["font"])
                    if elem.get("align", "left") not in ("left", "center", "right"):
                        raise Problem("Unknown text alignment.")
                    if any(type(elem[k]) is not bool for k in ("baseline", "bold") if k in elem):
                        raise Problem("Bold and baseline must be true or false.")
                if kind in ("code128", "qrcode"):
                    self.check_text(elem.get("data", ""), 128 if kind == "code128" else 320)
                if kind == "code128" and (not elem.get("data") or "width" not in elem):
                    raise Problem("Code128 requires data and width.")
                if kind == "svg":
                    if ("data" in elem) == ("src" in elem):
                        raise Problem("SVG needs either inline data or a local SVG filename.")
                    if "src" in elem:
                        if not allow_svg_src:
                            raise Problem("Embed the SVG as data instead of using an external src.")
                        name = elem["src"]
                        if not isinstance(name, str) or not SVG_NAME.fullmatch(name) or ".." in name:
                            raise Problem("SVG sources must be single filenames in the template directory.")
                        path = self.templates / name
                        try:
                            if path.resolve().parent != self.templates or path.is_symlink():
                                raise Problem("SVG sources must be regular files in the template directory.")
                            raw = read_regular(path, SVG_LIMIT)
                        except (OSError, RuntimeError):
                            raise Problem(f"Cannot read SVG file: {name}.") from None
                    elif isinstance(elem["data"], str):
                        raw = elem["data"].encode("utf-8")
                    else:
                        raise Problem("Inline SVG must be text.")
                    text = inspect_svg(raw)
                    svg_total += len(raw)
                    if svg_total > YAML_LIMIT:
                        raise Problem("Total SVG content exceeds 128 KiB.", 413)
                    if inline_svg:
                        elem.pop("src", None)
                        elem["data"] = text
                normalized.append(elem)
            except Problem as exc:
                raise Problem(f"Element {index}: {exc}", exc.status) from None
        return {"label": size, "elements": normalized}

    @staticmethod
    def check_text(value, limit, max_lines=1):
        if not isinstance(value, str) or len(value) > limit or value.count("\n") >= max_lines:
            raise Problem("Text or barcode data is too long or is not a string.")
        variables = VARIABLE.findall(value)
        if len(variables) > 8:
            raise Problem("At most eight placeholders are allowed per element.")
        if any(v not in ("{serial}", "{serial_display}", "{serial_display_wide}") for v in variables):
            raise Problem("Supported placeholders: {serial}, {serial_display}, {serial_display_wide}.")

    @staticmethod
    def has_svg_src(template):
        return any(e["type"] == "svg" and "src" in e for e in template.get("elements", []))

    def yaml_for(self, template, *, portable=False):
        validated = self.validate(template, inline_svg=portable, allow_svg_src=portable)
        if portable and self.has_svg_src(template):
            template = {**template, "elements": validated["elements"]}
        raw = yaml.safe_dump(template, sort_keys=False, allow_unicode=True).encode("utf-8")
        if len(raw) > YAML_LIMIT:
            raise Problem("YAML exceeds 128 KiB.", 413)
        # Enforce the on-disk parser limits for graphical edits, too.
        self.parse(raw)
        return raw

    def load(self, name):
        target = self.template_path(name)
        try:
            raw = read_regular(target, YAML_LIMIT)
        except FileNotFoundError:
            raise Problem("Template not found.", 404) from None
        except OSError:
            raise Problem("Template is not a readable regular file.") from None
        return raw, self.parse(raw, allow_svg_src=True)

    def adapter_call(self, *args):
        if isinstance(self.adapter, LocalAdapter):
            try:
                if args[0] == "active":
                    return self.adapter.active()
                if args[0] == "activate":
                    self.adapter.activate(args[1])
                    return b""
                raise ValueError(f"Unsupported adapter command: {args[0]}")
            except (OSError, ValueError):
                logging.exception("Local label selection command failed: %s", args[0])
                raise Problem("Could not read or change the local label selection.", 503) from None
        try:
            return subprocess.run([self.adapter, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  check=True, timeout=6).stdout
        except (OSError, subprocess.SubprocessError):
            logging.exception("Label adapter command failed: %s", args[0])
            raise Problem("The device could not report or change the active label.", 503) from None

    def active_path(self):
        raw = self.adapter_call("active")
        try:
            value = raw.decode("utf-8").rstrip("\r\n")
            path = Path(value)
            if not value:
                return None
            if len(raw) <= 4096 and "\n" not in value and "\r" not in value and "\x00" not in value and path.is_absolute():
                return path
        except (UnicodeError, ValueError):
            pass
        raise Problem("The device reported an invalid active label.", 503)

    def status(self):
        with self.lock:
            names = self.list_templates()
            try:
                active = self.active_path()
                return {"templates": names, "fonts": self.list_fonts(), "dpi": self.dpi,
                        "active": active.name if active else None,
                        "activeId": next((name for name in names if self.template_path(name) == active), None),
                        "activeKnown": True}
            except Problem as exc:
                return {"templates": names, "fonts": self.list_fonts(), "dpi": self.dpi,
                        "active": None, "activeId": None, "activeKnown": False, "activeError": str(exc)}

    def save(self, name, template, existing=False, version=None, raw=None):
        target = self.template_path(name)
        if raw is None:
            raw = self.yaml_for(template)
        else:
            self.parse(raw)
        with self.lock:
            present = os.path.lexists(target)
            if present and not existing:
                raise Problem("That template ID already exists. Choose a new ID.", 409)
            if existing:
                if not present:
                    raise Problem("Template not found.", 404)
                current, _ = self.load(name)
                if version != revision(current):
                    raise Problem("This template changed since it was opened. Reload it or save a copy.", 409)
                active = self.active_path()
                if active and active.resolve() == target:
                    raise Problem("The active label is protected. Save a copy and activate it explicitly.", 409)
            elif len(self.list_templates()) >= MAX_TEMPLATES:
                raise Problem("Template storage is full.", 409)
            atomic_write(target, raw)
        return revision(raw)

    def activate(self, name, version):
        with self.lock:
            raw, template = self.load(name)
            if version != revision(raw):
                raise Problem("This template changed since it was opened. Reload it before activating.", 409)
            self.preview(template, SAMPLE, require_fonts=True)
            self.adapter_call("activate", str(self.template_path(name)))
            return self.status()

    def add_font(self, name, raw):
        if not isinstance(name, str) or not ID.fullmatch(name):
            raise Problem("Use 1–64 letters, digits, hyphens or underscores for the font ID.")
        signatures = {b"\x00\x01\x00\x00": ".ttf", b"OTTO": ".otf", b"true": ".ttf"}
        if len(raw) < 12 or len(raw) > FONT_LIMIT or raw[:4] not in signatures:
            raise Problem("Upload a standalone TrueType or OpenType font up to 2 MiB.")
        with self.lock:
            stem = self.fonts / name
            if any(os.path.lexists(stem.with_suffix(ext)) for ext in (".ttf", ".otf")):
                raise Problem("That font ID already exists. Choose a new ID.", 409)
            if len(self.list_fonts()) >= MAX_FONTS:
                raise Problem("Font storage is full.", 409)
            self.worker("font", raw)
            atomic_write(stem.with_suffix(signatures[raw[:4]]), raw)

    def delete_font(self, name):
        with self.lock:
            paths = [path for path, _ in self.font_files(name)]
            if not paths:
                raise Problem(f"Unknown font ID: {name}.", 404)
            active = self.active_path()
            if active is not None:
                try:
                    # Inspect references only: an adapter may select YAML outside the
                    # editor's directory, with its own relative SVG sources.
                    data = self.read_yaml(read_regular(active.resolve(strict=True), YAML_LIMIT))
                    elements = data.get("elements", []) if isinstance(data, dict) else None
                    if not isinstance(elements, list) or not all(isinstance(e, dict) for e in elements):
                        raise Problem("Invalid active template.")
                except (OSError, RuntimeError, Problem):
                    raise Problem("Cannot verify the active template's font references.", 503) from None
                if any(e.get("font") == name for e in elements):
                    raise Problem(f"The active template uses font {name}. Activate a different template before deleting it.", 409)
            for path in paths:
                path.unlink()
            return self.list_fonts()

    def preview_font(self, name, sample):
        if not isinstance(sample, str) or len(sample) > 80 or (sample and not sample.isprintable()):
            raise Problem("Enter up to 80 printable characters for the font sample.")
        with self.lock:
            path = self.find_font(name)
            if path is None:
                raise Problem(f"Unknown font ID: {name}.", 404)
            return self.worker("font-preview", json.dumps({"path": str(path), "sample": sample or FONT_SAMPLE}).encode())

    def preview(self, template, serial, *, vector=False, require_fonts=False):
        if not isinstance(serial, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", serial):
            raise Problem("Enter a sample serial of 1–40 letters, digits, hyphens or underscores.")
        data = self.validate(template, inline_svg=True)
        resolved = {name: self.find_font(name) for name in sorted({e["font"] for e in data["elements"] if "font" in e})}
        missing = [name for name, path in resolved.items() if path is None]
        if missing and require_fonts:
            raise Problem(f"Cannot activate: missing fonts: {', '.join(missing)}.", 409)
        for element in data["elements"]:
            if element.get("font") in missing:
                # Renderer default is bundled DejaVu Sans; the original YAML stays unchanged.
                del element["font"]
        font_map = {name: str(path) for name, path in resolved.items() if path is not None}
        return self.worker("vector" if vector else "render",
                           json.dumps({"data": data, "serial": serial,
                                       "dpi": self.dpi, "fonts": font_map, "serial_groups": self.serial_groups}).encode())

    def worker(self, command, payload):
        if not self.render_slot.acquire(timeout=1):
            raise Problem("The renderer is busy. Try again.", 503)
        try:
            result = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--worker", command],
                                    input=payload, capture_output=True, timeout=6)
            if result.returncode or len(result.stdout) > 2 * 1024 * 1024:
                error = result.stderr.decode(errors="replace").strip()[:300] if result.returncode == 2 else ""
                raise Problem(error or "The font or label could not be rendered within resource limits.", 422)
            return result.stdout
        except subprocess.TimeoutExpired:
            raise Problem("Rendering exceeded the time limit.", 422) from None
        finally:
            self.render_slot.release()


def revision(raw):
    return sha256(raw).hexdigest()


def render_worker(command):
    # The HTTP process never parses fonts or rasterizes a user-controlled label.
    resource.setrlimit(resource.RLIMIT_AS, (256 * 1024 * 1024,) * 2)
    resource.setrlimit(resource.RLIMIT_CPU, (4, 5))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    try:
        from PIL import Image, ImageDraw, ImageFont
        if command == "font":
            font = ImageFont.truetype(io.BytesIO(sys.stdin.buffer.read(FONT_LIMIT + 1)), 40)
            font.getmask("ABCDEFGHIJKLMNOPQRSTUVWXYZ 0123456789")
            return 0
        if command == "font-preview":
            payload = json.load(sys.stdin)
            raw = read_regular(payload["path"], FONT_LIMIT)
            sample = payload["sample"]
            image = Image.new("L", (720, 128), 255)
            draw = ImageDraw.Draw(image)
            size = 42
            while True:
                font = ImageFont.truetype(io.BytesIO(raw), size)
                left, top, right, bottom = draw.textbbox((0, 0), sample, font=font)
                if (right - left <= 688 and bottom - top <= 96) or size <= 1:
                    break
                size = max(1, min(size - 1, size * 688 // max(1, right - left), size * 96 // max(1, bottom - top)))
            draw.text((16 - left, (128 - top - bottom) // 2), sample, font=font, fill=0)
            image.save(sys.stdout.buffer, format="PNG")
            return 0
        from pylabelprinter import LabelTemplate, render_template
        payload = json.load(sys.stdin)
        serial = payload["serial"]
        parts = [serial]
        groups = payload["serial_groups"]
        if groups and sum(groups) == len(serial):
            parts = []
            start = 0
            for count in groups:
                parts.append(serial[start:start + count])
                start += count
        variables = {"serial": serial, "serial_display": " ".join(parts), "serial_display_wide": "  ".join(parts)}
        if command == "vector":
            from pylabelprinter.web.vector_preview import render_vector_preview
            result = render_vector_preview(payload["data"], dpi=payload["dpi"],
                                           variables=variables, font_map=payload["fonts"])
            json.dump(result, sys.stdout, allow_nan=False)
            return 0
        image = render_template(LabelTemplate.from_data(payload["data"]), dpi=payload["dpi"],
                                variables=variables, font_map=payload["fonts"])
        image.save(sys.stdout.buffer, format="PNG")
        return 0
    except (ValueError, OSError, ImportError, RuntimeError) as exc:
        print(str(exc)[:280], file=sys.stderr)
        return 2


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, store):
        self.store = store
        self.token = secrets.token_urlsafe(32)
        self.requests = threading.BoundedSemaphore(8)
        super().__init__(address, Handler)

    def process_request(self, request, address):
        if not self.requests.acquire(blocking=False):
            self.shutdown_request(request)
            return
        request.settimeout(4)
        try:
            super().process_request(request, address)
        except BaseException:
            self.requests.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.requests.release()


class Handler(BaseHTTPRequestHandler):
    server_version = "LabelWeb"
    sys_version = ""

    def log_message(self, fmt, *args):
        logging.info("%s - %s", self.client_address[0], fmt % args)

    def one_header(self, name):
        values = self.headers.get_all(name, [])
        if len(values) > 1:
            raise Problem(f"Duplicate {name} header.")
        return values[0] if values else ""

    def verify_origin(self, post):
        host = self.one_header("Host")
        if not host:
            raise Problem("Host header is required.", 400)
        if isinstance(self.server.store.adapter, LocalAdapter) and self.server.server_address[0] == "127.0.0.1":
            port = self.server.server_port
            allowed = {f"{name}:{port}" for name in ("localhost", "127.0.0.1")}
            if port == 80:
                allowed.update(("localhost", "127.0.0.1"))
            if host.lower() not in allowed:
                raise Problem("Use localhost or 127.0.0.1 to access the local editor.", 403)
        origin = self.one_header("Origin")
        if self.one_header("Sec-Fetch-Site") not in ("", "none", "same-origin") or (
            origin and origin.lower() != "http://" + host.lower()
        ):
            raise Problem("Cross-origin requests are not allowed.", 403)
        if post and (not origin or not hmac.compare_digest(self.one_header("X-Label-CSRF").encode(),
                                                          self.server.token.encode())):
            raise Problem("Invalid origin or CSRF token. Reload the editor and retry.", 403)

    def reply(self, body, content_type, status=200, filename=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; "
                         "img-src 'self' blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(body)

    def json_reply(self, value, status=200):
        self.reply(json.dumps(value).encode(), "application/json; charset=utf-8", status)

    def body(self, kind, limit):
        if self.one_header("Transfer-Encoding"):
            raise Problem("Transfer-Encoding is not supported.")
        if self.one_header("Content-Type").partition(";")[0].strip() != kind:
            raise Problem(f"Expected {kind}.", 415)
        length = self.one_header("Content-Length")
        if not re.fullmatch(r"[0-9]{1,8}", length):
            raise Problem("A bounded Content-Length is required.", 411)
        count = int(length)
        if count > limit:
            raise Problem("Upload exceeds the size limit.", 413)
        data = self.rfile.read(count)
        if len(data) != count:
            raise Problem("Incomplete upload.")
        return data

    def json_body(self, limit=JSON_LIMIT):
        try:
            value = json.loads(self.body("application/json", limit))
        except (json.JSONDecodeError, UnicodeError, RecursionError, ValueError) as exc:
            if isinstance(exc, Problem):
                raise
            raise Problem("Invalid JSON.") from None
        if not isinstance(value, dict):
            raise Problem("Expected a JSON object.")
        return value

    def do_GET(self):
        self.dispatch(False)

    def do_POST(self):
        self.dispatch(True)

    def dispatch(self, post):
        try:
            self.verify_origin(post)
            if post:
                self.post()
            else:
                self.get()
        except Problem as exc:
            self.json_reply({"error": str(exc)}, exc.status)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except UnicodeError:
            self.json_reply({"error": "Text must use valid Unicode."}, 400)
        except Exception:
            logging.exception("Label web request failed")
            self.json_reply({"error": "The label service could not complete the request."}, 500)

    def get(self):
        files = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
                 "/style.css": ("style.css", "text/css")}
        store = self.server.store
        if self.path in files:
            file, mime = files[self.path]
            self.reply((ASSETS / file).read_bytes(), mime + "; charset=utf-8")
        elif self.path == "/api/state":
            self.json_reply({**store.status(), "csrf": self.server.token, "sample": SAMPLE})
        elif match := re.fullmatch(r"/api/templates/([A-Za-z0-9_-]+)(/yaml)?", self.path):
            name = match[1]
            raw, data = store.load(name)
            if match[2]:
                self.reply(raw, "application/yaml; charset=utf-8", filename=name + ".yaml")
            else:
                version = revision(raw)
                if store.has_svg_src(data):
                    raw = store.yaml_for(data, portable=True)
                    data = store.read_yaml(raw)
                self.json_reply({"id": name, "template": data, "version": version, "yaml": raw.decode()})
        else:
            raise Problem("Not found.", 404)

    def post(self):
        store = self.server.store
        if match := re.fullmatch(r"/api/fonts/([A-Za-z0-9_-]+)", self.path):
            store.add_font(match[1], self.body("application/octet-stream", FONT_LIMIT))
            self.json_reply({"fonts": store.list_fonts()}, 201)
            return
        if match := re.fullmatch(r"/api/fonts/([A-Za-z0-9_-]+)/(preview|delete)", self.path):
            if match[2] == "preview":
                options = require_object(self.json_body(2048), {"sample"}, "font preview")
                self.reply(store.preview_font(match[1], options.get("sample", "")), "image/png")
            else:
                require_object(self.json_body(2048), set(), "font deletion")
                self.json_reply({"fonts": store.delete_font(match[1])})
            return
        if self.path not in {"/api/preview", "/api/vector-preview", "/api/yaml", "/api/parse", "/api/templates", "/api/activate"}:
            raise Problem("Not found.", 404)
        data = self.json_body()
        if self.path in {"/api/preview", "/api/vector-preview"}:
            vector = self.path == "/api/vector-preview"
            self.reply(store.preview(data.get("template"), data.get("serial", SAMPLE), vector=vector),
                       "application/json; charset=utf-8" if vector else "image/png")
        elif self.path == "/api/yaml":
            self.reply(store.yaml_for(data.get("template"), portable=True), "application/yaml; charset=utf-8")
        elif self.path == "/api/parse":
            raw = data.get("yaml")
            if not isinstance(raw, str):
                raise Problem("Provide native YAML text.")
            self.json_reply({"template": store.parse(raw)})
        elif self.path == "/api/activate":
            self.json_reply(store.activate(data.get("id"), data.get("version")))
        else:
            name = data.get("id")
            if "yaml" in data:
                raw = data["yaml"]
                if not isinstance(raw, str):
                    raise Problem("Provide native YAML text.")
                raw = raw.encode()
                template = None
            else:
                raw = None
                template = data.get("template")
            new_version = store.save(name, template, existing=data.get("existing") is True,
                                     version=data.get("version"), raw=raw)
            self.json_reply({"id": name, "version": new_version})


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--worker" and sys.argv[2] in ("font", "font-preview", "render", "vector"):
        return render_worker(sys.argv[2])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--listen", default="127.0.0.1", choices=("127.0.0.1", "0.0.0.0"))
    parser.add_argument("--data-dir", type=Path, help="Local data directory (selection, templates and fonts)")
    parser.add_argument("--templates", type=Path, help="Override the templates directory")
    parser.add_argument("--fonts", type=Path, help="Override the fonts directory")
    parser.add_argument("--adapter", help="Use the device adapter executable instead of local selection")
    parser.add_argument("--dpi", type=int, default=DPI, choices=(203, 300))
    parser.add_argument("--serial-groups", help="Optional comma-separated lengths for display-only serial grouping")
    args = parser.parse_args()
    groups = ()
    if args.serial_groups:
        if not re.fullmatch(r"[1-9][0-9]?(?:,[1-9][0-9]?){0,39}", args.serial_groups):
            parser.error("--serial-groups requires comma-separated positive lengths")
        groups = tuple(map(int, args.serial_groups.split(",")))
        if sum(groups) > 40:
            parser.error("--serial-groups must total at most 40")
    if args.data_dir is not None:
        templates = args.templates or args.data_dir / "templates"
        fonts = args.fonts or args.data_dir / "fonts"
    else:
        if not args.adapter:
            parser.error("--data-dir is required for local mode")
        if args.templates is None or args.fonts is None:
            parser.error("--templates and --fonts are required with --adapter when --data-dir is not set")
        templates = args.templates
        fonts = args.fonts
    adapter = args.adapter if args.adapter else LocalAdapter(args.data_dir)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    with Server((args.listen, args.port), Store(templates, fonts, adapter, args.dpi, groups)) as server:
        logging.info("Label editor listening on http://%s:%s", args.listen, server.server_port)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
