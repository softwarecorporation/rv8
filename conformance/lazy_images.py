"""Check HTTP requests as well as DOM state for viewport-driven image loads."""

import argparse
import json
import threading
import time
from collections import Counter

from compare import rv8
from wpt import Handler, RENDERER, WPTServer


PAGE = b'''<!doctype html><style>
body { margin: 0; height: 22000px }
img { position: absolute; top: 20000px; width: 32px; height: 32px }
</style>
<img id="control" src="/images/green-1x1.png?control">
<img id="promote" loading="LAZY" src="/images/green-1x1.png?promote">
<img id="scroll" loading="lazy" src="/images/green-1x1.png?scroll">
<img id="replace" loading="lazy" src="/images/green-1x1.png?old">'''


class ImageHandler(Handler):
    def do_GET(self):
        if self.path.startswith('/images/'):
            with self.server.lock:
                self.server.requests[self.path.partition('?')[2]] += 1
        super().do_GET()


def check(server, evaluate, expected, widths, visible=False):
    # Keep pumping even when the DOM already looks right: prefetch can otherwise
    # escape detection before the server has processed the request.
    start = time.monotonic()
    while True:
        state = json.loads(evaluate('''JSON.stringify(Array.from(document.images, i => {
            const rect = i.getBoundingClientRect();
            return [i.naturalWidth, i.naturalHeight, i.complete,
                    rect.top < innerHeight && rect.bottom > 0];
        }))'''))
        with server.lock:
            counts = server.requests.copy()
        elapsed = time.monotonic() - start
        if counts - Counter(expected) or elapsed > 5:
            raise AssertionError(f'expected {expected} and widths {widths}, got {counts} and {state}')
        if elapsed >= 0.5 and counts == Counter(expected) and state == [
                [w, w, bool(w), visible] for w in widths]:
            print(f'PASS {counts}, widths {widths}, visible={visible}')
            return
        time.sleep(0.05)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--renderer', default=RENDERER)
    args = parser.parse_args()
    with WPTServer(('127.0.0.1', 0), ImageHandler) as server:
        server.generated = {'test.html': PAGE}
        server.generated_headers = {}
        server.requests = Counter()
        server.lock = threading.Lock()
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with rv8(args.renderer, f'http://127.0.0.1:{server.server_port}/test.html') as (_, evaluate):
                check(server, evaluate, ['control'], [1, 0, 0, 0])
                evaluate("document.getElementById('promote').loading = 'eager'")
                check(server, evaluate, ['control', 'promote'], [1, 1, 0, 0])
                evaluate("document.getElementById('replace').src = '/images/green-2x2.png?new'")
                check(server, evaluate, ['control', 'promote'], [1, 1, 0, 0])
                evaluate("scrollTo(0, 19900); 'scrolled'")
                check(server, evaluate, ['control', 'promote', 'scroll', 'new'], [1, 1, 1, 2], True)
        finally:
            server.shutdown()


if __name__ == '__main__':
    main()
