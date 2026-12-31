"""Exercise the WPT fixture server and the renderer's input hook."""

import unittest
from contextlib import closing
from http.client import HTTPConnection
from mimetypes import MimeTypes
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch
from urllib.parse import quote

if __package__:
    from . import wpt
else:
    import wpt


class FixtureServer(unittest.TestCase):
    def test_xml_documents_without_system_mime_types(self):
        server = wpt.WPTServer(('127.0.0.1', 0), wpt.Handler)
        self.addCleanup(server.server_close)
        server.generated = {'common/dummy.xhtml': b'<html/>', 'data.xml': b'<data/>', 'override.xhtml': b'plain'}
        server.generated_headers = {'override.xhtml': [('Content-Type', 'text/plain')]}
        Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(server.shutdown)
        with patch('mimetypes.guess_type', MimeTypes(filenames=()).guess_type):
            for path, expected in [('common/dummy.xhtml', 'application/xhtml+xml'),
                                   ('data.xml', 'application/xml'),
                                   ('override.xhtml', 'text/plain')]:
                with closing(HTTPConnection(*server.server_address, timeout=5)) as conn:
                    conn.request('GET', '/' + path)
                    with conn.getresponse() as response:
                        self.assertEqual(response.status, 200)
                        self.assertEqual(response.getheader('Content-Type'), expected)
                        self.assertEqual(response.read(), server.generated[path])


class MouseActions(unittest.TestCase):
    @unittest.skipUnless(wpt.RENDERER.is_file(), 'build the release conformance renderer first')
    def test_click_reveals_next_drag_target(self):
        page = '''<!doctype html>
        <button id="show">Show</button><button id="drag" hidden>Drag here</button>
        <script>const test_driver_internal = {};</script>
        <script>''' + wpt.INPUT_DRIVER.decode() + '''</script>
        <script>
        window.__rv8_wpt = 'pending';
        const events = [];
        const source = document.querySelector('#show'), target = document.querySelector('#drag');
        source.onclick = () => { events.push('click'); target.hidden = false; };
        target.onmousedown = () => events.push('down');
        target.onmousemove = e => { if (e.buttons === 1) events.push('held'); };
        target.onmouseup = () => events.push('up');
        const move = (origin, x = 0) => ({type: 'pointerMove', origin, x, y: 0});
        const down = {type: 'pointerDown', button: 0}, up = {type: 'pointerUp', button: 0};
        const actions = [move(source), down, up, move(target), down, move(target, 3), up];
        test_driver_internal.action_sequence([
            {type: 'none', actions: actions.map(() => ({type: 'pause', duration: 16}))},
            {type: 'pointer', parameters: {pointerType: 'mouse'}, actions}
        ]).then(() => window.__rv8_wpt = JSON.stringify(events),
                error => window.__rv8_wpt = JSON.stringify(error.message));
        </script>'''
        with TemporaryDirectory() as directory:
            hosts = Path(directory) / 'hosts'
            hosts.touch()
            result = wpt.run('data:text/html,' + quote(page), 15, wpt.RENDERER, 768, hosts)
        self.assertEqual(result, ['click', 'down', 'held', 'up'])


if __name__ == '__main__':
    unittest.main()
