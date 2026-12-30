"""Exercise the WPT input hook with a release conformance renderer."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote

if __package__:
    from . import wpt
else:
    import wpt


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
