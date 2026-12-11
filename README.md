# pylabelprinter

Python library and CLI for thermal label printers.

`pylabelprinter` currently focuses on USB-connected Phomemo label printers and
provides three main building blocks:

- printer discovery and status queries
- image printing
- YAML-based label templates

## Current scope

### Supported printers

- `Phomemo M120`
- `Phomemo M221`

### What it can do

- discover supported USB printers
- query printer information such as firmware, serial number, battery and paper state
- configure paper type, auto-off time and print density
- print PIL images on labels
- render and print YAML label templates

### Current limitations

- currently Linux-oriented
- currently USB-oriented
- currently focused on supported Phomemo models only
- no promise of cross-platform support yet

## Installation

```bash
pip install pylabelprinter

# Optional USB dependency
pip install pylabelprinter[usb]

# Optional Code 128 template support
pip install 'pylabelprinter[code128]'
```

## Local web editor

On Linux, install the optional web dependencies and start the editor:

```sh
pip install 'pylabelprinter[web]'
pylabelprinter-web --data-dir ./editor-data
```

Open <http://127.0.0.1:8765/>. The editor uses native YAML, provides an SVG work preview and a separate print raster, and supports custom font previews. Local mode uses a test selection adapter: choosing an active template records a local preference without printing. A device can supply its own executable adapter with `--adapter`, `--templates` and `--fonts`.

Keep the default loopback binding unless all clients on the chosen network are trusted. The editor does not provide user authentication. Phomemo printing also requires `python-lzo`; the local editor does not.

## Python usage

### Open the first supported printer

```python
from PIL import Image

import pylabelprinter
from pylabelprinter import Label

with pylabelprinter.open() as printer:
		print(f"Model: {printer.model}")
		print(f"Firmware: {printer.firmware_version}")
		print(f"Battery: {printer.battery_level}")
		print(f"Paper loaded: {printer.has_paper}")

		image = Image.open("label.png")
		printer.print_image(image, Label(30, 20))
```

### Open a specific model

```python
import pylabelprinter

with pylabelprinter.open(model="M221") as printer:
		info = printer.get_info()
		print(info)
```

### Direct driver usage

```python
from PIL import Image

from pylabelprinter import Label
from pylabelprinter.printers import PhomemoM221

printer = PhomemoM221.find_usb()
printer.connect()
try:
		image = Image.open("label.png")
		printer.print_image(image, Label(30, 20), copies=1)
finally:
		printer.disconnect()
```

## CLI usage

After installation, the `pylabelprinter` command is available.

### List supported printers

```bash
pylabelprinter list
```

### Show printer information

```bash
pylabelprinter info --model M221
```

### Print an image

```bash
pylabelprinter print label.png --label 30x20 --model M221
```

### Print a test label

```bash
pylabelprinter test --label 30x20 --model M221
```

### Render a template to an image

```bash
pylabelprinter render-template label.yaml out.png --model M221
```

### Print a template

```bash
pylabelprinter print-template label.yaml --model M221 --var name=Widget --var code=1234
```

## YAML templates

Supported template elements:

- `text`
- `line`
- `qrcode`
- `code128`

Notes:

- text positioning uses `top`/`bottom` by default
- use `baseline: true` to interpret vertical position as text baseline
- line elements use `start` and `end` points plus optional `width`
- template variables can be passed from Python or CLI

Example:

```yaml
label:
	width: 70mm
	height: 80mm

elements:
	- type: line
		start:
			x: 25mm
			y: 0mm
		end:
			x: 25mm
			y: 80mm
		width: 0.5mm

	- type: text
		left: 4mm
		top: 15mm
		baseline: true
		size: 3mm
		text: "{name}"

	- type: qrcode
		left: 35mm
		top: 10mm
		width: 20mm
		data: "{code}"
```

Python rendering example:

```python
from pylabelprinter import render_template

image = render_template("""
label:
	width: 30mm
	height: 20mm
elements:
	- type: text
		left: 2mm
		top: 10mm
		text: "{name}"
""", variables={"name": "Demo"})
```

### Code 128 and custom fonts

Save this as `inventory.yaml`:

```yaml
label:
  width: 60mm
  height: 30mm

elements:
  - type: code128
    left: 3mm
    top: 3mm
    width: 54mm
    height: 12mm
    data: "{code}"

  - type: text
    left: 3mm
    top: 18mm
    size: 3mm
    font: inventory
    text: "{code}"
```

Code 128 requires the `code128` extra. The required `width` includes both quiet
zones. Modules are drawn at a uniform whole number of printer dots, and each
quiet zone is at least ten modules wide. If the box is too narrow at the render
DPI, rendering raises an error rather than squeezing the barcode. The complete
box must fit on the label. Keep other elements outside the barcode box. The bar
`height` defaults to `10mm`. Optional `rotate` accepts `0`, `90`, `180`, or `270`
degrees counterclockwise. `width` and `height` describe the unrotated box;
positions apply to the rotated box. Quote literal codes with leading zeros in YAML.

Omit `font` to use the bundled DejaVu Sans, regular or bold according to `bold`.
An explicit `font` selects the exact face; select a separate ID for a custom bold
face. IDs use letters, digits, `_`, or `-` and start with a letter or digit. YAML
cannot supply a font path. In Python, pass a trusted `font_map` of IDs to file
paths, a trusted `font_dir` containing `<ID>.ttf` or `<ID>.otf`, or both. The map
takes precedence. Both `render_template` and `print_template` accept these
options:

```python
from pylabelprinter import render_template

image = render_template(
    "inventory.yaml", variables={"code": "001234"},
    font_map={"inventory": "/path/to/trusted/InventorySans.ttf"},
)
```

To use a directory from the CLI, place `inventory.ttf` in the trusted directory:

```bash
pylabelprinter --model M221 render-template inventory.yaml out.png --font-dir ./fonts --var code=001234
pylabelprinter --model M221 print-template inventory.yaml --font-dir ./fonts --var code=001234
```

## Development

```bash
cd pylabelprinter
pip install -e ".[dev]"
pytest
```

## License

MIT License
