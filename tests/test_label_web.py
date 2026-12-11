import http.client
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest

from PIL import Image

if any(importlib.util.find_spec(name) is None for name in ('resource', 'yaml')):
    raise unittest.SkipTest('The optional web editor requires Unix and PyYAML.')

from pylabelprinter.web.label_web import FONT_LIMIT, SAMPLE, LocalAdapter, Problem, Server, Store, revision


ICON = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect width="10" height="10" fill="#999999"/></svg>'
LEGACY = b"""# keep existing comments
label: {width: 40mm, height: 30mm}
elements:
  - {type: text, text: '{serial_display_wide}', top: 2mm, size: 2mm}
  - {type: line, start: {x: 2, y: 7}, end: {x: 12, y: 7}, width: 1px}
  - {type: qrcode, data: '{serial}', left: 2mm, top: 10mm, width: 8mm}
  - {type: code128, data: '{serial}', left: 2mm, top: 22mm, width: 34mm, height: 5mm}
  - {type: svg, src: 'Example icon.svg', left: 16mm, top: 10mm, width: 5mm}
"""
NATIVE = LEGACY.replace(b"src: 'Example icon.svg'", b"data: '" + ICON + b"'")


class ServiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import pylabelprinter
        cls.package_dir = Path(pylabelprinter.__file__).parent

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        selection = base / 'selection'
        self.adapter = base / 'adapter'
        self.adapter.write_text(f'''#!/bin/sh
case "$1" in
  active) if [ -f '{selection}' ]; then cat '{selection}'; fi ;;
  activate) printf '%s\\n' "$2" > '{selection}' ;;
  *) exit 5 ;;
esac
''')
        self.adapter.chmod(0o700)
        self.store = Store(base / 'templates', base / 'fonts', self.adapter)
        (self.store.templates / 'Example icon.svg').write_bytes(ICON)
        self.server = Server(('127.0.0.1', 0), self.store)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .02})
        self.thread.start()
        self.host = f'127.0.0.1:{self.server.server_port}'
        _, _, raw = self.request('GET', '/api/state')
        self.csrf = json.loads(raw)['csrf']

    def tearDown(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()
        self.tmp.cleanup()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection(self.host, timeout=9)
        try:
            conn.request(method, path, body, headers or {})
            response = conn.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            conn.close()

    def post(self, path, value, overrides=None, content_type='application/json'):
        headers = {'Origin': 'http://' + self.host, 'X-Label-CSRF': self.csrf,
                   'Content-Type': content_type, **(overrides or {})}
        return self.request('POST', path, json.dumps(value) if content_type == 'application/json' else value, headers)

    def create(self, id, raw=NATIVE):
        status, _, reply = self.post('/api/templates', {'id': id, 'yaml': raw.decode()})
        self.assertEqual(status, 200, reply)
        return json.loads(reply)['version']

    @unittest.skipUnless(all(importlib.util.find_spec(name) is not None
                             for name in ('barcode', 'cairosvg', 'qrcode')),
                         'Install pylabelprinter[web] to exercise all renderers.')
    def test_create_preview_export_and_activate(self):
        status, headers, body = self.request('GET', '/')
        self.assertEqual(status, 200)
        self.assertIn(b'id="overlays"', body)
        self.assertIn("frame-ancestors 'none'", headers['Content-Security-Policy'])
        first = self.create('first')
        self.store.template_path('second').write_bytes(LEGACY)
        second = revision(LEGACY)
        self.assertIsNone(self.store.active_path())
        status, headers, raw = self.request('GET', '/api/templates/first/yaml')
        self.assertEqual((status, raw), (200, NATIVE))
        self.assertIn('first.yaml', headers['Content-Disposition'])
        template = self.store.load('first')[1]
        status, headers, body = self.post('/api/preview', {'template': template, 'serial': SAMPLE})
        self.assertEqual(status, 200, body if status != 200 else '')
        self.assertEqual(headers['Content-Type'], 'image/png')
        image = Image.open(io.BytesIO(body))
        self.assertEqual(image.size, (319, 239))
        self.assertEqual(image.getextrema(), (0, 255))
        original_raster = body
        status, headers, body = self.post('/api/vector-preview', {'template': template, 'serial': SAMPLE})
        self.assertEqual(status, 200, body if status != 200 else '')
        self.assertEqual(headers['Content-Type'], 'application/json; charset=utf-8')
        scene = json.loads(body)
        self.assertAlmostEqual(scene['width'], 40, delta=0.15)
        self.assertAlmostEqual(scene['height'], 30, delta=0.15)
        self.assertEqual(len(scene['elements']), len(template['elements']))
        self.assertTrue(all(entry['bounds'] and entry['svg'] for entry in scene['elements']))
        status, _, raster = self.post('/api/preview', {'template': template, 'serial': SAMPLE})
        self.assertEqual((status, raster), (200, original_raster))
        status, _, body = self.post('/api/activate', {'id': 'first', 'version': first})
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)['activeId'], 'first')
        self.assertEqual(self.store.active_path(), self.store.templates / 'first.yaml')
        self.assertEqual(self.post('/api/templates', {'id': 'first', 'existing': True, 'version': first,
                                                      'template': template})[0], 409)
        self.assertEqual(self.post('/api/activate', {'id': 'second', 'version': 'stale'})[0], 409)
        self.assertEqual(self.post('/api/activate', {'id': 'second', 'version': second})[0], 200)
        template['elements'][0]['top'] = '8mm'
        status, _, body = self.post('/api/templates', {'id': 'first', 'existing': True, 'version': first,
                                                       'template': template})
        self.assertEqual(status, 200, body)
        self.assertEqual(self.store.load('first')[1]['elements'][0]['top'], '8mm')
        self.assertEqual(self.store.active_path().name, 'second.yaml')

    def test_lan_hostname_and_same_origin(self):
        host = f'label-editor.test:{self.server.server_port}'
        self.assertEqual(self.request('GET', '/api/state')[0], 200)
        self.assertEqual(self.request('GET', '/api/state', headers={'Host': host})[0], 200)
        data = {'id': 'lan-label', 'yaml': NATIVE.decode()}
        self.assertEqual(self.post('/api/templates', data, {'Host': host})[0], 403)
        self.assertEqual(self.post('/api/templates', data, {'Host': host, 'Origin': 'http://' + host})[0], 200)

    def test_cross_origin_and_csrf(self):
        path = '/api/templates'
        data = {'id': 'not-created', 'yaml': NATIVE.decode()}
        self.assertEqual(self.post(path, data, {'Origin': 'http://example.test'})[0], 403)
        self.assertEqual(self.post(path, data, {'Origin': ''})[0], 403)
        self.assertEqual(self.post(path, data, {'X-Label-CSRF': 'invalid'})[0], 403)
        self.assertEqual(self.post(path, data, {'Sec-Fetch-Site': 'cross-site'})[0], 403)
        self.assertEqual(self.request('GET', '/api/state', headers={'Origin': 'null'})[0], 403)
        self.assertEqual(self.store.list_templates(), [])

    def test_limits_and_native_yaml_schema(self):
        for broken in ('a: &a [*a]', 'label: {width: 40mm, width: 45mm}', 'label: {width: .inf}',
                       'label: {height: 300mm}', 'unsupported_key: example', '!!map [1]', 'elements: ' + '[' * 20 + ']' * 20,
                       'elements: [{type: text, font: ../private}]', 'elements: [{type: svg, src: /etc/hosts}]',
                       'elements: [{type: svg, src: "../Example icon.svg"}]'):
            with self.subTest(broken=broken):
                self.assertEqual(self.post('/api/parse', {'yaml': broken})[0], 400)
        self.assertEqual(self.post('/api/parse', {'yaml': '#' * (128 * 1024 + 1)})[0], 413)
        self.assertEqual(self.post('/api/fonts/myfont', b'', {'Content-Length': str(FONT_LIMIT + 1)},
                                   content_type='application/octet-stream')[0], 413)
        ids = [{'type': 'text'}] * 65
        self.assertEqual(self.post('/api/preview', {'template': {'elements': ids}})[0], 400)
        self.assertEqual(self.post('/api/templates', {'id': '../evil', 'yaml': NATIVE.decode()})[0], 400)

    def test_svg_references_and_symlinks_are_rejected(self):
        for injection in ('<image href="file:///etc/hosts"/>', '<use href="#x"/>',
                          '<rect style="fill:u&#114;l(http://example.test)"/>', '<style>@import "http://e.test";</style>',
                          '<rect fill="url(#x)"/>', '<?xml-stylesheet href="file:///etc/hosts"?>',
                          '<g xml:base="http://example.test"/>', '<path d="M 1e50000 0"/>'):
            svg = f'<svg xmlns="http://www.w3.org/2000/svg">{injection}</svg>'
            with self.subTest(svg=svg), self.assertRaises(Problem):
                self.store.validate({'elements': [{'type': 'svg', 'data': svg}]})
        with self.assertRaises(Problem):
            self.store.validate({'elements': [{'type': 'svg', 'data': '<!DOCTYPE svg [<!ENTITY x "a">]><svg>&x;</svg>'}]})
        stray = Path(self.tmp.name) / 'stray.svg'
        stray.write_bytes(ICON)
        (self.store.templates / 'linked.svg').symlink_to(stray)
        with self.assertRaises(Problem):
            self.store.validate({'elements': [{'type': 'svg', 'src': 'linked.svg'}]})
        (self.store.templates / 'linked.yaml').symlink_to(stray)
        self.assertEqual(self.request('GET', '/api/templates/linked')[0], 400)

    def test_legacy_svg_loads_and_exports_inline_without_rewriting_source(self):
        target = self.store.template_path('legacy')
        target.write_bytes(LEGACY)
        status, _, body = self.request('GET', '/api/templates/legacy')
        self.assertEqual(status, 200, body)
        opened = json.loads(body)
        self.assertEqual(opened['version'], revision(LEGACY))
        self.assertEqual(opened['template']['elements'][-1]['data'], ICON.decode())
        self.assertNotIn('src', opened['template']['elements'][-1])
        self.assertEqual(self.post('/api/parse', {'yaml': opened['yaml']})[0], 200)
        status, _, content = self.request('GET', '/api/templates/legacy/yaml')
        self.assertEqual((status, content), (200, LEGACY))
        self.assertEqual(target.read_bytes(), LEGACY)

        original = self.store.load('legacy')[1]
        status, _, body = self.post('/api/yaml', {'template': original})
        self.assertEqual(status, 200, body)
        exported = self.store.parse(body)
        self.assertEqual(exported, opened['template'])
        self.assertEqual(self.post('/api/parse', {'yaml': LEGACY.decode()})[0], 400)
        self.assertEqual(self.post('/api/templates', {'id': 'copy', 'yaml': LEGACY.decode()})[0], 400)
        self.assertEqual(self.post('/api/templates', {'id': 'copy', 'template': original})[0], 400)
        self.assertEqual(self.post('/api/templates', {'id': 'copy', 'yaml': opened['yaml']})[0], 200)

    def upload_font(self, name):
        raw = (self.package_dir / 'fonts' / 'DejaVuSans.ttf').read_bytes()
        status, _, body = self.post(f'/api/fonts/{name}', raw, content_type='application/octet-stream')
        self.assertEqual(status, 201, body)
        return json.loads(body)['fonts']

    def test_font_upload_and_bounded_png_preview(self):
        path = self.package_dir / 'fonts' / 'DejaVuSans.ttf'
        raw = path.read_bytes()
        status, _, body = self.post('/api/fonts/sample-font', raw, content_type='application/octet-stream')
        self.assertEqual(status, 201, body)
        self.assertEqual(json.loads(body)['fonts'], ['sample-font'])
        self.assertEqual(self.post('/api/fonts/sample-font', raw, content_type='application/octet-stream')[0], 409)
        self.assertEqual(self.post('/api/fonts/corrupt', b'OTTO' * 8, content_type='application/octet-stream')[0], 422)
        template = {'elements': [{'type': 'text', 'text': 'Uploaded', 'font': 'sample-font'}]}
        self.assertEqual(self.post('/api/preview', {'template': template})[0], 200)
        preview = '/api/fonts/sample-font/preview'
        status, headers, default = self.post(preview, {})
        self.assertEqual(status, 200, default)
        self.assertEqual(headers['Content-Type'], 'image/png')
        with Image.open(io.BytesIO(default)) as image:
            self.assertEqual(image.size, (720, 128))
            self.assertEqual(image.getextrema(), (0, 255))
        status, _, custom = self.post(preview, {'sample': 'Ü ' + 'W' * 78})
        self.assertEqual(status, 200, custom)
        self.assertNotEqual(custom, default)
        for invalid in ({'sample': 'x' * 81}, {'sample': 'line\nbreak'}, {'sample': None}, {'size': 1000}):
            self.assertEqual(self.post(preview, invalid)[0], 400)
        self.assertEqual(self.post(preview, {}, {'X-Label-CSRF': 'invalid'})[0], 403)
        self.assertEqual(self.post('/api/fonts/unknown/preview', {})[0], 404)
        self.assertEqual(self.request('GET', '/api/fonts/sample-font')[0], 404)

    def test_missing_fonts_roundtrip_and_fallback_but_cannot_activate(self):
        raw = b"# keep exact YAML and case\nelements: [{type: text, text: Example, font: 'Missing_Font', bold: true}]\n"
        status, _, body = self.post('/api/parse', {'yaml': raw.decode()})
        self.assertEqual(status, 200, body)
        template = json.loads(body)['template']
        self.assertEqual(template['elements'][0]['font'], 'Missing_Font')
        version = self.create('missing', raw)
        status, _, body = self.request('GET', '/api/templates/missing')
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)['yaml'].encode(), raw)
        status, _, body = self.post('/api/yaml', {'template': template})
        self.assertEqual(status, 200, body)
        self.assertEqual(self.store.parse(body), template)
        status, _, body = self.post('/api/templates', {'id': 'graphical', 'template': template})
        self.assertEqual(status, 200, body)
        self.assertEqual(self.store.load('graphical')[1], template)

        default = {'elements': [{'type': 'text', 'text': 'Example', 'bold': True}]}
        for path in ('/api/preview', '/api/vector-preview'):
            with self.subTest(path=path):
                status, _, fallback = self.post(path, {'template': template})
                self.assertEqual(status, 200, fallback)
                self.assertEqual(self.post(path, {'template': default})[2], fallback)
        self.assertEqual(template['elements'][0]['font'], 'Missing_Font')
        status, _, body = self.post('/api/activate', {'id': 'missing', 'version': version})
        self.assertEqual(status, 409, body)
        self.assertIn(b'Missing_Font', body)
        self.assertIsNone(self.store.active_path())
        self.assertEqual(self.upload_font('Missing_Font'), ['Missing_Font'])
        self.assertEqual(self.post('/api/activate', {'id': 'missing', 'version': version})[0], 200)

    def test_font_deletion_protects_active_references_and_keeps_drafts(self):
        self.upload_font('Installed')
        self.upload_font('Unused')
        active = self.create('active', b'elements: [{type: text, text: Example, font: Installed}]\n')
        plain = self.create('plain', b'elements: []\n')
        self.assertEqual(self.post('/api/activate', {'id': 'active', 'version': active})[0], 200)
        delete = '/api/fonts/Installed/delete'
        self.assertEqual(self.post(delete, {}, {'X-Label-CSRF': 'invalid'})[0], 403)
        self.assertEqual(self.post(delete, {'force': True})[0], 400)
        self.assertEqual(self.post(delete, {})[0], 409)
        self.assertEqual(self.post('/api/fonts/Unused/delete', {})[0], 200)
        self.assertEqual(self.post('/api/activate', {'id': 'plain', 'version': plain})[0], 200)
        status, _, body = self.post(delete, {})
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body), {'fonts': []})
        self.assertEqual(self.post(delete, {})[0], 404)
        self.assertEqual(json.loads(self.request('GET', '/api/state')[2])['fonts'], [])
        self.assertEqual(self.store.load('active')[1]['elements'][0]['font'], 'Installed')
        self.assertEqual(self.post('/api/activate', {'id': 'active', 'version': active})[0], 409)

    def test_font_deletion_checks_legacy_external_active_template_and_fails_closed(self):
        self.upload_font('Protected')
        self.upload_font('Unused')
        base = Path(self.tmp.name)
        external = base / 'external.yaml'
        external.write_bytes(b'elements: [{type: text, font: Protected}, {type: svg, src: external.svg}]\n')
        (base / 'selection').write_text(f'{external}\n')
        self.assertEqual(self.post('/api/fonts/Protected/delete', {})[0], 409)
        self.assertEqual(self.post('/api/fonts/Unused/delete', {})[0], 200)
        external.write_text('elements: [')
        self.assertEqual(self.post('/api/fonts/Protected/delete', {})[0], 503)
        self.assertEqual(self.store.list_fonts(), ['Protected'])


class LocalAdapterTests(unittest.TestCase):
    def test_seed_activate_and_reopen(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            adapter = LocalAdapter(base)
            store = Store(base / 'templates', base / 'fonts', adapter)
            first = store.template_path('first')
            second = store.template_path('second')
            self.assertIsNone(store.active_path())
            first.write_bytes(b'elements: []\n')
            second.write_bytes(b'elements: []\n')
            self.assertTrue(adapter.seed_default(first))
            self.assertFalse(adapter.seed_default(second))
            self.assertEqual(store.status()['activeId'], 'first')
            version = store.save('third', {'elements': []})
            self.assertEqual(store.activate('third', version)['activeId'], 'third')

            reopened_adapter = LocalAdapter(base)
            reopened = Store(store.templates, store.fonts, reopened_adapter)
            self.assertFalse(reopened_adapter.seed_default(first))
            self.assertEqual(reopened.status()['activeId'], 'third')
            with self.assertRaises(Problem) as exc:
                reopened.save('third', {'elements': []}, existing=True, version=version)
            self.assertEqual(exc.exception.status, 409)


if __name__ == '__main__':
    unittest.main()
