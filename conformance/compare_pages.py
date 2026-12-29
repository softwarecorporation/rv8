"""Run the checked in-page workloads published on rv8.tsc.hk on macOS."""

import argparse
import hashlib
import json
import math
import os
import platform
import subprocess
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

from playwright.sync_api import sync_playwright

if __package__:
    from . import compare
    from .compare_calendar import javascript_calendar
    from .compare_search import javascript_search
else:
    import compare
    from compare_calendar import javascript_calendar
    from compare_search import javascript_search


WORKLOADS = {
    'rows': partial(compare.batch, count=compare.ROWS),
    'table-edits': compare.table_edits,
    'article-edits': compare.article_edits,
    'javascript-feed': compare.javascript_feed,
    'wide-blocks': compare.wide_blocks,
}
EXTRA_JS = {'javascript-calendar': javascript_calendar, 'javascript-search': javascript_search}


def order(items, index):
    # A balanced Latin square and its reverse: twice per position and ordered pair.
    keys = list(items)
    offsets = [0, 1, -1, 2, -2]
    if len(keys) != len(offsets):
        raise ValueError('The ten-round schedule requires five entries')
    if index % 2:
        offsets.reverse()
    return [keys[(index + offset) % 5] for offset in offsets]


def stage_source(evaluate, script):
    # Ladybird's WebDriver rejects large HTTP requests. Transfer the same source
    # on every engine and check the full round trip before starting any timer.
    evaluate('globalThis.benchmarkSource = ""')
    for start in range(0, len(script), 4096):
        chunk = json.dumps(script[start:start + 4096], ensure_ascii=False)
        evaluate(f'globalThis.benchmarkSource += {chunk}; 0')
    # Neither the warmup nor the next evaluation can change the verified input.
    source = evaluate('Object.defineProperty(globalThis, "benchmarkSource", '
                      '{writable:false, configurable:false}).benchmarkSource')
    if source != script:
        raise RuntimeError('Workload source changed in transit')


@contextmanager
def page_urls(same_origin):
    pages = {'initial': compare.URL}
    pages.update({key: f'{compare.URL}<!--{key}-->' for key in WORKLOADS | EXTRA_JS})
    if not same_origin:
        yield pages
        return

    # Serve the same documents, not files from the working directory. Different
    # paths force real navigations while keeping the origin fixed.
    bodies = {f'/{key}': url.removeprefix('data:text/html,').encode() for key, url in pages.items()}

    class Fixture(BaseHTTPRequestHandler):
        timeout = 10

        def do_GET(self):
            if self.headers.get('Host') != host or self.path not in bodies:
                self.send_error(404)
                return
            body = bodies[self.path]
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Fixture) as server:
        host = f'127.0.0.1:{server.server_port}'
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            yield {key: f'http://{host}/{key}' for key in pages}
        finally:
            server.shutdown()
            thread.join()


def run(binary, rounds, *, same_origin=False):
    versions = {}
    scripts = {}
    results = {
        'started': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        'cpu': subprocess.check_output(['sysctl', '-n', 'machdep.cpu.brand_string'], text=True).strip(),
        'cores': os.cpu_count(), 'macOS': platform.mac_ver()[0], 'python': platform.python_version(),
        'rendererSha256': hashlib.sha256(binary.read_bytes()).hexdigest(),
        'navigation': 'same-origin-http' if same_origin else 'data',
        'versions': versions, 'scriptSha256': scripts, 'runs': [],
    }
    workloads = WORKLOADS | EXTRA_JS
    with page_urls(same_origin) as urls, sync_playwright() as driver:
        initial = urls['initial']
        engines = {
            'rv8': partial(compare.rv8, binary, initial),
            'chromium': partial(compare.reference, driver.chromium, initial, versions=versions),
            'webkit': partial(compare.reference, driver.webkit, initial, versions=versions),
            'firefox': partial(compare.reference, driver.firefox, initial, versions=versions),
            'ladybird': partial(compare.ladybird, initial, versions=versions),
        }
        for i in range(rounds):
            for engine in order(engines, i):
                print(f'Round {i + 1}: {engine}', flush=True)
                previous = versions.copy()
                with engines[engine]() as (_, evaluate, navigate):
                    if same_origin and evaluate('location.href') != initial:
                        raise RuntimeError(f'{engine}: unexpected initial URL')
                    if engine in previous and versions[engine] != previous[engine]:
                        raise RuntimeError(f'{engine} changed versions during the run')
                    run = {'round': i + 1, 'engine': engine, 'load1': round(os.getloadavg()[0], 2), 'ms': {}}
                    # Keep the original five positions balanced. Run the additional
                    # JavaScript cases afterwards, alternating their order by round.
                    extra = list(reversed(EXTRA_JS)) if i % 2 else list(EXTRA_JS)
                    for key in order(WORKLOADS, (i * 3) % 10) + extra:
                        navigate(urls[key])
                        if same_origin and evaluate('location.href') != urls[key]:
                            raise RuntimeError(f'{engine}: unexpected URL for {key}')
                        token = str(time.time_ns())
                        page = evaluate(f'globalThis.pageToken = "{token}"; '
                                        'JSON.stringify([innerWidth, innerHeight, devicePixelRatio, '
                                        'document.compatMode, document.hidden, document.querySelector("main").childNodes.length])')
                        if page != '[800,600,1,"CSS1Compat",false,0]':
                            raise RuntimeError(f'{engine}: unexpected page state: {page}')

                        def checked(expected, script):
                            # Keep the script fixed. Reject a replay from any previous
                            # document or from the warmup on the current document.
                            script = ('(() => { const result = ' + script + '; '
                                      'globalThis.pageSample = (globalThis.pageSample || 0) + 1; '
                                      'return globalThis.pageToken + "/" + globalThis.pageSample + ":" + result; })()')
                            digest = hashlib.sha256(script.encode()).hexdigest()
                            if scripts.setdefault(key, digest) != digest:
                                raise RuntimeError(f'{engine}: {key} script changed')
                            if key in EXTRA_JS:
                                if expected == 1:
                                    stage_source(evaluate, script)
                                script = '(0, eval)(globalThis.benchmarkSource)'
                            serial, _, result = evaluate(script).partition(':')
                            if serial != f'{token}/{expected}' or not result:
                                raise RuntimeError(f'{engine}: {key} expected fresh evaluation {expected}')
                            return result

                        for serial in (1, 2):
                            if serial == 2:
                                evaluate('document.querySelector("main").textContent = ""; 0')
                                time.sleep(0.5)
                            page_ms, _ = workloads[key](partial(checked, serial))
                            if type(page_ms) not in (int, float) or not math.isfinite(page_ms) or page_ms <= 0:
                                raise RuntimeError(f'{engine}: invalid {key} timing: {page_ms}')
                        run['ms'][key] = round(page_ms, 6)
                        print(f'  {key}: {page_ms:.3f} ms', flush=True)
                    results['runs'].append(run)
    if hashlib.sha256(binary.read_bytes()).hexdigest() != results['rendererSha256']:
        raise RuntimeError('RV8 binary changed during the run')
    results['finished'] = datetime.now(timezone.utc).isoformat(timespec='seconds')
    return results


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    parser.add_argument('--same-origin', action='store_true', help='serve all documents from one loopback origin')
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument('--smoke', action='store_true', help='check one round without exporting results')
    target.add_argument('--output', type=Path, help='write the full ten rounds to a new JSON file')
    args = parser.parse_args()
    if args.output and args.output.exists():
        parser.error('output already exists')
    result = run(args.binary.resolve(strict=True), 1 if args.smoke else 10, same_origin=args.same_origin)
    if args.output:
        with args.output.open('x') as out:
            json.dump(result, out, ensure_ascii=False, indent=2, allow_nan=False)
            out.write('\n')
